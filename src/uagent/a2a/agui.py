"""AG-UI translation layer for the A2A server (prototype).

One AG-UI run wraps one A2A task.  Internal happenings of the turn --
streamed answer / reasoning deltas from the display channel, tool call
starts and results from the ``llm_flow_helpers`` tool event sink, and
the process-global ``human_ask`` state -- are translated here into
AG-UI 1.0 events.

Event objects follow the AG-UI 1.0 schemas, which are closed: each
event type carries only its own fields.  ``threadId`` / ``runId``
therefore appear only on RUN_STARTED and RUN_FINISHED, and the
per-run replay sequence number rides in every event's ``metadata``
as ``metadata.seq`` (the SSE stream also mirrors it as the SSE
``id:`` line).  Events are kept in a bounded per-run buffer so an SSE
client can replay from a ``seq`` and then follow live (the reconnect
path).

The interrupts use UAG's native wait form, not AG-UI's
finish-and-resume form: when the turn blocks in ``human_ask``, a
CUSTOM event named ``human_ask`` goes out and the run keeps waiting;
the answer comes back through ``POST /agui/runs/{run_id}/answer`` and
is put into the waiting call's queue.  The same wait form serves the
PreToolUse hook a client may declare on the run: before a matching
tool call executes, a CUSTOM event named ``hook`` goes out and the
call blocks for the client's allow / deny / argument-replacement
decision.  Cancelling the run wakes a pending hook wait with a
denial, so the cancelled turn unwinds instead of sitting out the
hook timeout in its worker thread.  Secret (password) answers are
never logged or emitted here -- only the question leaves the process,
and tool arguments are secret-masked and size-bounded before an
event is built.

A run may also carry per-run options declared in the run payload
(``model``, ``systemPromptAppend``, ``maxTurns``, ``outputFormat``):
the server parses them into a run scope and binds it for the turn,
the A2A engine applies the model override and the extra system
text, and the round loop resolves its tool-round limit from it.
The turn accumulates token usage and its stop reason into the
same scope; RUN_FINISHED carries the usage totals when any were
reported, and a turn that stopped at the round limit finishes
with the ``max_tool_rounds`` outcome instead of ``success``.  A
run that declared an output schema gets its final answer
validated by the engine (with one repair turn); a match rides
RUN_FINISHED as ``structuredOutput``, and a final answer that
still does not match finishes with the
``structured_output_invalid`` outcome.

The run is also bound as the hooks engine's event observer for its
turn: engine events fired while the turn runs (SubagentStart /
SubagentStop, PreCompact, Notification, the tool events, ...) are
mirrored as CUSTOM events named ``hook_event``.  They are
observations only -- the engine's plugin hooks and the AG-UI
PreToolUse decision round trip are separate mechanisms.  The
sub-agent lifecycle additionally goes out as the dedicated AG-UI
events SUBAGENT_STARTED / SUBAGENT_FINISHED / SUBAGENT_ERROR,
because the sub-agent tool attaches the call's identity (a fresh
``subagentRunId`` and the agent's name, plus the outcome at stop
time) to its SubagentStart / SubagentStop observer notifications.
Background sub-agent jobs publish the same dedicated events from
the job manager's lifecycle notices, which the A2A server routes
to the run that owns the job (:meth:`AguiRun.emit_subagent_job_notice`);
there the job id itself is the ``subagentRunId``, so a client can
correlate the events with the id ``spawn_sub_agent`` returned.

The terminal events carry the run's token usage in the upstream
AG-UI shape: a list of ``TokenUsage`` entries.  UAG's ledger keeps
run-wide totals only, so the list holds a single entry naming the
run's effective provider and model (recorded on the run scope when
the engine built the turn's client).  RUN_ERROR carries the same
list when the failed turn had already accumulated totals.

Image generation progress rides the same scope-callback pattern as
the attachment delivery report: the image tools report streamed
partial and final images through the core ``image_event`` callback,
which the A2A server routes into the bound run scope, and the run
publishes each one as a CUSTOM event named ``image_progress``
carrying the partial / final flag and the image bytes (base64, the
``{name, mediaType, data}`` shape).  The final image also reaches
the client as the tool result's attachment; the progress events are
the live preview, as in the Web UI.
"""

from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import os
import queue
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..runtime.display_channel import DisplayChannel, StreamDelta
from ..runtime.token_ledger import TokenUsage
from ..runtime.tool_result_display import bound_display_text
from ..utils.secret_mask import mask_args
from .agui_attachments import MAX_ATTACHMENTS, MAX_TOTAL_BYTES, is_valid_media_type

EVENT_BUFFER_MAXLEN = 1000
_RUN_REGISTRY_MAX = 128

# Bounds for tool arguments carried by TOOL_CALL_ARGS: the masked
# argument document stays valid JSON, with long strings and wide
# containers cut down per value.
_ARGS_MAX_STRING_CHARS = 500
_ARGS_MAX_ITEMS = 50
_ARGS_MAX_DEPTH = 4

TERMINAL_EVENT_TYPES = frozenset({"RUN_FINISHED", "RUN_ERROR"})

# The run scope's flat usage totals under their AG-UI TokenUsage
# names.  reasoningTokens has no counterpart in the totals (the
# ledger never accumulates it), so it is never sent.
_USAGE_TOTAL_KEYS = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "total_tokens": "totalTokens",
    "cache_read_input_tokens": "cachedInputTokens",
    "cache_write_input_tokens": "cacheWriteInputTokens",
}

# Sub-agent result statuses that mean the call failed; they mirror
# the set sub_agent_tool itself treats as a failed call.
_SUBAGENT_ERROR_STATUSES = frozenset({"error", "blocked", "failed"})

# Terminal background-job states that did not complete.  Upstream
# AG-UI has no outcome for them (SubagentOutcome is success /
# suspended, and a job in one of these states is over, not paused),
# so they are published as SUBAGENT_ERROR with the state as ``code``.
_SUBAGENT_JOB_ERROR_STATES = frozenset({"blocked", "failed", "cancelled", "timed_out"})


def _token_usage_entries(
    totals: Any,
    *,
    provider: str = "",
    model: str = "",
) -> list[dict[str, Any]]:
    """The run's flat usage totals as an AG-UI ``usage`` list.

    The ledger keeps run-wide totals only (no per-provider or
    per-model split), so the list holds a single entry naming the
    run's effective provider and model.  Counts a provider never
    reported stay absent rather than reading as zero, and totals
    with nothing countable yield no entry at all.
    """
    if not isinstance(totals, dict) or not totals:
        return []
    entry: dict[str, Any] = {}
    if provider:
        entry["provider"] = provider
    if model:
        entry["model"] = model
    for flat, camel in _USAGE_TOTAL_KEYS.items():
        value = totals.get(flat)
        if isinstance(value, int) and not isinstance(value, bool):
            entry[camel] = value
    if not any(key in entry for key in _USAGE_TOTAL_KEYS.values()):
        return []
    return [entry]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _bound_args(value: Any, *, depth: int = 0) -> Any:
    """Bound a masked argument value so the JSON stays small and valid."""
    if isinstance(value, str):
        return bound_display_text(value, max_chars=_ARGS_MAX_STRING_CHARS)
    if depth >= _ARGS_MAX_DEPTH:
        return bound_display_text(str(value), max_chars=_ARGS_MAX_STRING_CHARS)
    if isinstance(value, dict):
        return {
            key: _bound_args(item, depth=depth + 1)
            for key, item in list(value.items())[:_ARGS_MAX_ITEMS]
        }
    if isinstance(value, (list, tuple)):
        return [_bound_args(item, depth=depth + 1) for item in value[:_ARGS_MAX_ITEMS]]
    return value


def _masked_subagent_result(result: dict[str, Any]) -> dict[str, Any]:
    """A sub-agent result object with its secrets masked recursively.

    The tool-result path publishes only a secret-masked summary, so
    the dedicated sub-agent lifecycle events must not become a side
    channel for the values that path redacts: secret-looking keys
    lose their values and inline secrets in string values are
    masked, at any nesting depth.  Lengths are left alone
    (``truncate=False``): masking, not bounding, is this helper's
    job.
    """
    masked = mask_args(result, truncate=False)
    return masked if isinstance(masked, dict) else {}


def _tool_attachment_bytes(entry: dict[str, Any]) -> bytes | None:
    """The bytes of one tool-result attachment entry, if obtainable.

    Entries carry their bytes inline (base64, or a data URL) or name
    a server-local file; the first source that yields bytes wins.
    """
    for key in ("data_base64", "base64"):
        value = entry.get(key)
        if isinstance(value, str) and value:
            try:
                return base64.b64decode(value, validate=True)
            except (binascii.Error, ValueError):
                pass
    data_url = entry.get("data_url")
    if isinstance(data_url, str) and data_url.startswith("data:"):
        _head, sep, tail = data_url.partition(";base64,")
        if sep and tail:
            try:
                return base64.b64decode(tail, validate=True)
            except (binascii.Error, ValueError):
                pass
    for key in ("path", "saved_path", "file_path"):
        value = entry.get(key)
        if isinstance(value, str) and value:
            try:
                path = Path(value)
                if path.is_file() and path.stat().st_size <= MAX_TOTAL_BYTES:
                    return path.read_bytes()
            except OSError:
                pass
    return None


def _tool_attachment_name(entry: dict[str, Any]) -> str:
    value = entry.get("name")
    if isinstance(value, str):
        cleaned = "".join(ch for ch in value.strip() if ord(ch) >= 32)[:255]
        if cleaned:
            return cleaned
    for key in ("path", "saved_path", "file_path"):
        path_value = entry.get(key)
        if isinstance(path_value, str) and path_value:
            base = Path(path_value).name
            if base:
                return base[:255]
    return "attachment"


def _tool_attachment_media_type(entry: dict[str, Any], name: str) -> str:
    for key in ("mime", "mediaType", "type"):
        value = entry.get(key)
        if isinstance(value, str) and is_valid_media_type(value.strip()):
            return value.strip().lower()
    guessed, _encoding = mimetypes.guess_type(name)
    if guessed and is_valid_media_type(guessed):
        return guessed
    return "application/octet-stream"


def tool_result_wire_attachments(raw: Any) -> list[dict[str, Any]]:
    """Shape tool-result attachments for a TOOL_CALL_RESULT event.

    The wire carries the bytes themselves (base64), in the same
    {name, mediaType, data} shape as a run's request attachments --
    never a server-local path, so any client can use them.  Entries
    whose bytes cannot be obtained, and anything past the request
    attachments' count / total-size caps, are dropped rather than
    failing the run.
    """
    if not isinstance(raw, list):
        return []
    wire: list[dict[str, Any]] = []
    total = 0
    for entry in raw:
        if len(wire) >= MAX_ATTACHMENTS:
            break
        if not isinstance(entry, dict):
            continue
        data = _tool_attachment_bytes(entry)
        if data is None or total + len(data) > MAX_TOTAL_BYTES:
            continue
        total += len(data)
        name = _tool_attachment_name(entry)
        wire.append(
            {
                "name": name,
                "mediaType": _tool_attachment_media_type(entry, name),
                "data": base64.b64encode(data).decode("ascii"),
            }
        )
    return wire


class AguiEventBuffer:
    """Bounded, thread-safe per-run event log with replay + follow."""

    def __init__(self, maxlen: int = EVENT_BUFFER_MAXLEN) -> None:
        self._cond = threading.Condition()
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._next_seq = 0
        self._finished = False

    def append(self, event: dict[str, Any]) -> dict[str, Any]:
        with self._cond:
            return self._append_locked(event)

    def append_if_not_finished(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Append ``event`` unless a terminal event already landed.

        The finished check and the append happen under the same
        lock, so a caller that prepared the event while its run was
        still open (a background job notice, say, whose result had
        to be parsed and masked first) cannot publish past the
        terminal event when termination wins that race: the event
        is dropped and ``None`` is returned instead.
        """
        with self._cond:
            if self._finished:
                return None
            return self._append_locked(event)

    def _append_locked(self, event: dict[str, Any]) -> dict[str, Any]:
        metadata = dict(event.get("metadata") or {})
        metadata["seq"] = self._next_seq
        event["metadata"] = metadata
        self._next_seq += 1
        self._events.append(event)
        if event.get("type") in TERMINAL_EVENT_TYPES:
            self._finished = True
        self._cond.notify_all()
        return event

    @property
    def finished(self) -> bool:
        with self._cond:
            return self._finished

    def wait_events(self, from_seq: int, timeout: float) -> list[dict[str, Any]]:
        """Events with ``metadata.seq >= from_seq``.

        Blocks up to ``timeout`` seconds for at least one event when
        none is available yet and the run has not finished; returns an
        empty list on timeout.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while True:
                events = [
                    e for e in self._events if int(e["metadata"]["seq"]) >= from_seq
                ]
                if events or self._finished:
                    return events
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(remaining)


def _background_command(command: dict[str, Any]) -> dict[str, str]:
    """A command as clients see it, with secrets in its text masked."""
    masked = mask_args({"label": str(command.get("label") or "")})
    return {
        "execId": str(command.get("exec_id") or ""),
        "toolName": str(command.get("tool") or ""),
        "label": bound_display_text(str(masked["label"]), max_chars=200),
    }


class AguiRun:
    """One AG-UI run: identity, event buffer, translation state."""

    def __init__(
        self,
        *,
        run_id: str,
        thread_id: str,
        task_id: str,
        hook_matchers: list[re.Pattern[str] | None] | None = None,
        hook_points: frozenset[str] | None = None,
        hook_timeout: float | None = None,
        run_scope: Any = None,
        external_tools: tuple[Any, ...] = (),
    ) -> None:
        self.run_id = run_id
        self.thread_id = thread_id
        self.task_id = task_id
        # Per-run options the client declared (model override, extra
        # system prompt text, tool-round limit) plus the outcome the
        # turn accumulates into it (usage totals, stop reason).  The
        # server binds this same object as the turn's run scope.
        self.run_scope = run_scope
        if run_scope is not None and hasattr(run_scope, "on_attachment_delivery"):
            # The engine reports how each attachment reached the model
            # once it has built the user message.
            run_scope.on_attachment_delivery = self.emit_attachment_delivery
        if run_scope is not None and hasattr(run_scope, "on_image_event"):
            # The core image-event callback reports streamed partial
            # and final images while an image tool runs.
            run_scope.on_image_event = self.emit_image_progress
        self.buffer = AguiEventBuffer()
        self._context_usage: dict[str, Any] | None = None
        self.running_commands: list[dict[str, str]] = []
        self.pending_ask: dict[str, Any] | None = None
        self._pending_queue: Any = None
        # PreToolUse hooks declared by the client for this run: a
        # list of compiled name matchers (None entry = all tools),
        # or None when the run declared no hooks at all.
        self._hook_matchers = hook_matchers
        # Context points (SessionStart / UserPromptSubmit) the client
        # declared for this run; empty when none were declared.
        self._hook_points = hook_points or frozenset()
        # Plain names of the tools the client declared for this run
        # (they execute in the client's process; see
        # :meth:`run_external_tool`).
        self._external_tool_names = frozenset(tool.name for tool in external_tools)
        self._hook_timeout = hook_timeout
        self._pending_hooks: dict[str, queue.Queue] = {}
        # Set when the run is cancelled: pending hook waits are woken
        # with a denial and later hook calls deny at once (see
        # :meth:`cancel_pending_hooks`).
        self._hooks_cancelled = threading.Event()
        self._executing = threading.Event()
        self._answer_streamed = False
        self._lock = threading.Lock()
        self._open_kind: str | None = None  # "answer" | "reasoning"
        self._open_span_id: str | None = None  # reasoning span
        self._open_message_id: str | None = None

    @property
    def finished(self) -> bool:
        return self.buffer.finished

    @property
    def is_executing(self) -> bool:
        """True once this run's own turn has produced activity.

        The tool sink and the stream relay are bound per run, so
        only the task actually executing this run sets this — a run
        still queued behind the A2A concurrency semaphore does not.
        This is an activity signal only: it is not proof that a
        pending ask belongs to this run (the ask's registered owner
        is), and an owned ask can precede any activity — a
        parallel-safe tool that needs confirmation runs before its
        tool-start event is emitted, and a non-streaming turn emits
        no deltas at all before its tools run.
        """
        return self._executing.is_set()

    # -- event plumbing ------------------------------------------------

    def _emit(self, event: dict[str, Any]) -> dict[str, Any]:
        event.setdefault("timestamp", _now_ms())
        return self.buffer.append(event)

    def _emit_if_not_finished(self, event: dict[str, Any]) -> dict[str, Any] | None:
        event.setdefault("timestamp", _now_ms())
        return self.buffer.append_if_not_finished(event)

    def emit_run_started(self) -> None:
        self._emit(
            {
                "type": "RUN_STARTED",
                "threadId": self.thread_id,
                "runId": self.run_id,
                "protocolVersion": "1.0",
            }
        )

    def on_hook_event(
        self,
        event_name: str,
        tool_name: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Bridge one hooks-engine event into this run's stream.

        Bound as the engine's event observer for the run's turn.
        The events are observations only (the engine's own plugin
        hooks and the PreToolUse decision round trip are separate
        mechanisms); an open text message is left open, since the
        turn continues past most of them.
        """
        value: dict[str, Any] = {"kind": "hook_event", "event": str(event_name)}
        if tool_name:
            value["toolName"] = str(tool_name)
        if isinstance(extra, dict):
            message = extra.get("message")
            if isinstance(message, str) and message:
                value["message"] = bound_display_text(message, max_chars=500)
        self._emit({"type": "CUSTOM", "name": "hook_event", "value": value})
        if isinstance(extra, dict):
            self._emit_subagent_event(str(event_name), extra)

    def _emit_subagent_event(self, event_name: str, extra: dict[str, Any]) -> None:
        """Publish one sub-agent lifecycle event in its dedicated form.

        The sub-agent tool attaches the call's identity to its
        SubagentStart / SubagentStop observer notifications (a fresh
        ``subagentRunId`` and the agent's name; the stop adds the
        outcome).  Upstream AG-UI has dedicated event types for this
        lifecycle, so the run publishes those alongside the generic
        ``hook_event`` mirror above.  A stop whose status reports a
        failure becomes SUBAGENT_ERROR; any other stop is
        SUBAGENT_FINISHED with a success outcome and, when the call
        returned a result object, that object as ``result`` with
        its secrets masked recursively.
        Notifications without an identity (anything fired outside
        the sub-agent tool) publish nothing here.
        """
        run_id = extra.get("subagentRunId")
        if not isinstance(run_id, str) or not run_id:
            return
        if event_name == "SubagentStart":
            self._emit(
                {
                    "type": "SUBAGENT_STARTED",
                    "subagentRunId": run_id,
                    "name": str(extra.get("agentName") or "sub_agent"),
                }
            )
        elif event_name == "SubagentStop":
            status = str(extra.get("status") or "")
            if status in _SUBAGENT_ERROR_STATUSES:
                message = extra.get("message")
                text = (
                    bound_display_text(message, max_chars=500)
                    if isinstance(message, str) and message
                    else f"sub-agent run ended with status {status}"
                )
                self._emit(
                    {
                        "type": "SUBAGENT_ERROR",
                        "subagentRunId": run_id,
                        "message": text,
                    }
                )
            else:
                event: dict[str, Any] = {
                    "type": "SUBAGENT_FINISHED",
                    "subagentRunId": run_id,
                    "outcome": {"type": "success"},
                }
                result = extra.get("result")
                if isinstance(result, dict):
                    event["result"] = _masked_subagent_result(result)
                self._emit(event)

    def emit_subagent_job_notice(
        self,
        notice: dict[str, Any],
        *,
        result_text: str | None = None,
        error_text: str | None = None,
    ) -> None:
        """Publish one background sub-agent job's lifecycle step.

        The job manager reports a job's start and its terminal
        transition as notices (the same notices the CLI / Web hosts
        print); the A2A server routes the notices of a task's jobs
        to that task's run.  The job id is the ``subagentRunId`` --
        it is the id ``spawn_sub_agent`` returned, so clients
        correlate the events with the job they already know.

        A completed job is SUBAGENT_FINISHED with a success
        outcome, carrying the job's result object (secrets masked
        recursively, as on the synchronous path) when the stored
        result text is a JSON object (the shape the synchronous
        sub-agent tool returns).  Every other terminal state is
        SUBAGENT_ERROR with the state as ``code``: the upstream
        outcome vocabulary (success / suspended) has no entry for
        a job that failed, was blocked, ran out of time or was
        cancelled, and a cancelled job in particular is over, not
        suspended -- it never resumes.  Nothing is published once
        the run itself has finished: no event may follow the
        terminal one.  The notices arrive on a manager thread while
        the run's own thread may be finishing it, so each publish
        goes through the buffer's atomic check-and-append: the
        early ``finished`` check below only skips the preparation
        work, the publish itself drops the event if termination
        won the race during it (parsing / masking the result).
        """
        if self.finished:
            return
        job_id = str(notice.get("job_id") or "")
        if not job_id:
            return
        event_kind = str(notice.get("event") or "")
        if event_kind == "started":
            self._emit_if_not_finished(
                {
                    "type": "SUBAGENT_STARTED",
                    "subagentRunId": job_id,
                    "name": str(notice.get("agent_name") or "sub_agent"),
                }
            )
            return
        if event_kind != "finished":
            return
        state = str(notice.get("state") or "")
        if state == "completed":
            event: dict[str, Any] = {
                "type": "SUBAGENT_FINISHED",
                "subagentRunId": job_id,
                "outcome": {"type": "success"},
            }
            if result_text:
                try:
                    parsed = json.loads(result_text)
                except (ValueError, TypeError):
                    parsed = None
                if isinstance(parsed, dict):
                    event["result"] = _masked_subagent_result(parsed)
            self._emit_if_not_finished(event)
            return
        if state not in _SUBAGENT_JOB_ERROR_STATES:
            return
        message = error_text or str(notice.get("reason") or "")
        text = (
            bound_display_text(message, max_chars=500)
            if message
            else f"sub-agent job ended with state {state}"
        )
        self._emit_if_not_finished(
            {
                "type": "SUBAGENT_ERROR",
                "subagentRunId": job_id,
                "message": text,
                "code": state,
            }
        )

    def emit_attachment_delivery(self, report: list[dict[str, Any]]) -> None:
        """Tell the client how each attachment reached the model.

        ``delivery`` is ``native`` (the provider's own input form),
        ``inlined`` (its text copied into the message) or ``path`` (the
        model reads the saved file with tools); every attachment is
        also saved and named by path.
        """
        self._emit(
            {
                "type": "CUSTOM",
                "name": "attachment_delivery",
                "value": {
                    "kind": "attachment_delivery",
                    "attachments": [dict(item) for item in report],
                },
            }
        )

    def emit_image_progress(self, event: dict[str, Any]) -> None:
        """Publish one streamed image (partial or final) to the client.

        ``event`` is the core image-event dict the image tools pass
        to the ``image_event`` callback: ``data_base64`` (a ``data:``
        URL is unwrapped, as the GUI consumer does), ``mime``,
        ``index`` and ``is_final``.  The bytes ride as a
        ``{name, mediaType, data}`` attachment -- bytes only, never a
        local path.  An event without image bytes publishes nothing.
        """
        if not isinstance(event, dict):
            return
        data = str(event.get("data_base64") or "")
        if not data:
            return
        mime = str(event.get("mime") or "")
        if data.startswith("data:") and "," in data:
            header, data = data.split(",", 1)
            mime = header[5:].split(";", 1)[0] or mime
        if not data:
            return
        mime = mime or "image/png"
        index = event.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index < 1:
            index = 1
        is_final = event.get("is_final")
        if not isinstance(is_final, bool):
            is_final = "partial" not in str(event.get("event") or "")
        ext = {"image/jpeg": "jpg", "image/webp": "webp"}.get(mime)
        if ext is None:
            subtype = mime.split("/", 1)[-1].strip()
            ext = subtype if subtype.isalnum() else "png"
        self._emit(
            {
                "type": "CUSTOM",
                "name": "image_progress",
                "value": {
                    "kind": "image_progress",
                    "partial": not is_final,
                    "index": index,
                    "image": {
                        "name": f"image-{index}.{ext}",
                        "mediaType": mime,
                        "data": data,
                    },
                },
            }
        )

    def on_background_command(self, notice: dict[str, Any]) -> None:
        """Tell the client that a background command of this thread ended.

        It may have been started by an earlier run. The output is not
        included; the model reads it with ``exec_poll``.
        """
        value: dict[str, Any] = {
            "kind": "background_command",
            **_background_command(notice),
            "state": str(notice.get("state") or "completed"),
        }
        returncode = notice.get("returncode")
        if isinstance(returncode, int):
            value["exitCode"] = returncode
        elapsed = notice.get("elapsed_sec")
        if isinstance(elapsed, (int, float)):
            value["elapsedSeconds"] = float(elapsed)
        self._emit({"type": "CUSTOM", "name": "background_command", "value": value})

    def on_token_usage(self, usage: TokenUsage) -> None:
        """Publish the token counts after each model call.

        ``context`` is how full the model's window is; ``usage`` is what
        the run used so far. Not affected by ``UAGENT_SHOW_USAGE``, which
        is about what UAG itself displays.
        """
        counts = usage.to_dict()
        if not counts:
            return
        self._context_usage = counts.get("context")
        self._emit(
            {
                "type": "CUSTOM",
                "name": "token_usage",
                "value": {"kind": "token_usage", **counts},
            }
        )

    def _usage_entries(self) -> list[dict[str, Any]]:
        """The run's accumulated usage totals in the AG-UI list shape."""
        scope = self.run_scope
        if scope is None:
            return []
        return _token_usage_entries(
            getattr(scope, "usage_totals", None),
            provider=str(getattr(scope, "effective_provider", "") or ""),
            model=str(getattr(scope, "effective_model", "") or ""),
        )

    def emit_run_finished(self, *, outcome: str, result: str = "") -> None:
        self.close_open_message()
        event: dict[str, Any] = {
            "type": "RUN_FINISHED",
            "threadId": self.thread_id,
            "runId": self.run_id,
            "outcome": {"type": outcome},
        }
        if result:
            event["result"] = result
        # Token usage the turn accumulated into the run scope, when
        # the providers reported any.  Fields a provider never
        # reported stay absent rather than reading as zero.
        scope = self.run_scope
        usage = self._usage_entries()
        if usage:
            event["usage"] = usage
        # How full the model's window was after the last model call.
        if self._context_usage:
            event["context"] = dict(self._context_usage)
        # Commands the run leaves running in the background. The thread's
        # next run reports their end.
        if self.running_commands:
            event["backgroundCommands"] = [
                _background_command(command) for command in self.running_commands
            ]
        # The whole result of a direct tool call; TOOL_CALL_RESULT only
        # carries an excerpt and the files.
        if scope is not None and getattr(scope, "tool_result", None):
            event["toolResult"] = dict(scope.tool_result)
        # The validated structured output, when the run declared an
        # output schema and its final answer matched it.
        if scope is not None:
            from ..runtime.identity_context import structured_output_of

            present, value = structured_output_of(scope)
            if present:
                event["structuredOutput"] = value
        self._emit(event)

    def emit_run_error(self, *, code: str, message: str) -> None:
        self.close_open_message()
        event: dict[str, Any] = {"type": "RUN_ERROR", "code": code, "message": message}
        # Usage the failed turn had already accumulated, in the same
        # shape RUN_FINISHED carries; absent when nothing was
        # reported before the failure.
        usage = self._usage_entries()
        if usage:
            event["usage"] = usage
        self._emit(event)

    # -- streamed text / reasoning deltas --------------------------------

    def on_stream_delta(self, text: str, kind: str) -> None:
        """Translate one display-channel delta into message events.

        A message opens on the first delta of a kind run and closes
        when the kind switches, when a tool call or an interrupt
        intervenes, or when the run ends.  Reasoning is a span
        (REASONING_START / REASONING_END) holding one streamed
        reasoning message (REASONING_MESSAGE_START / _CONTENT / _END).
        """
        if not text:
            return
        self._executing.set()
        kind = "reasoning" if kind == "reasoning" else "answer"
        if kind == "answer":
            self._answer_streamed = True
        with self._lock:
            if self._open_kind != kind:
                self._close_open_message_locked()
                self._open_kind = kind
                self._open_message_id = uuid4().hex
                if kind == "reasoning":
                    self._open_span_id = uuid4().hex
                    self._emit(
                        {
                            "type": "REASONING_START",
                            "messageId": self._open_span_id,
                        }
                    )
                    self._emit(
                        {
                            "type": "REASONING_MESSAGE_START",
                            "messageId": self._open_message_id,
                            "role": "reasoning",
                        }
                    )
                else:
                    self._emit(
                        {
                            "type": "TEXT_MESSAGE_START",
                            "messageId": self._open_message_id,
                            "role": "assistant",
                        }
                    )
            if kind == "reasoning":
                self._emit(
                    {
                        "type": "REASONING_MESSAGE_CONTENT",
                        "messageId": self._open_message_id,
                        "delta": text,
                    }
                )
            else:
                self._emit(
                    {
                        "type": "TEXT_MESSAGE_CONTENT",
                        "messageId": self._open_message_id,
                        "delta": text,
                    }
                )

    def _close_open_message_locked(self) -> None:
        if self._open_kind is None:
            return
        if self._open_kind == "reasoning":
            self._emit(
                {
                    "type": "REASONING_MESSAGE_END",
                    "messageId": self._open_message_id,
                }
            )
            self._emit({"type": "REASONING_END", "messageId": self._open_span_id})
        else:
            self._emit({"type": "TEXT_MESSAGE_END", "messageId": self._open_message_id})
        self._open_kind = None
        self._open_span_id = None
        self._open_message_id = None

    def close_open_message(self) -> None:
        with self._lock:
            self._close_open_message_locked()

    # -- tool events (the llm_flow_helpers sink) ---------------------------

    def on_tool_event(self, event: dict[str, Any]) -> None:
        """Translate one tool sink notification into tool events.

        Arguments are secret-masked and size-bounded here, before any
        event exists, so a raw secret never enters the run's event
        buffer.  The arguments travel as one TOOL_CALL_ARGS delta
        holding the masked JSON document, closed by TOOL_CALL_END.
        """
        phase = event.get("phase")
        name = str(event.get("name") or "")
        call_id = str(event.get("call_id") or "")
        self._executing.set()
        with self._lock:
            if phase == "start":
                # A tool call ends the assistant message that carried
                # it; text after the result is a new message.
                self._close_open_message_locked()
                args = event.get("args")
                masked = mask_args(args) if isinstance(args, dict) else {}
                args_json = json.dumps(
                    _bound_args(masked), ensure_ascii=False, default=str
                )
                self._emit(
                    {
                        "type": "TOOL_CALL_START",
                        "toolCallId": call_id,
                        "toolCallName": name,
                    }
                )
                self._emit(
                    {
                        "type": "TOOL_CALL_ARGS",
                        "toolCallId": call_id,
                        "delta": args_json,
                    }
                )
                self._emit({"type": "TOOL_CALL_END", "toolCallId": call_id})
            elif phase == "result":
                summary = bound_display_text(
                    str(event.get("summary") or ""), max_chars=400
                )
                result_event: dict[str, Any] = {
                    "type": "TOOL_CALL_RESULT",
                    "messageId": uuid4().hex,
                    "toolCallId": call_id,
                    "content": summary,
                    "role": "tool",
                    "metadata": {"status": str(event.get("status") or "")},
                }
                attachments = tool_result_wire_attachments(event.get("attachments"))
                if attachments:
                    result_event["attachments"] = attachments
                self._emit(result_event)

    def emit_answer_if_not_streamed(self, text: str) -> None:
        """Surface the final answer as a message when it never streamed.

        With streaming disabled, the production final-answer path
        prints to the default output document instead of the bound
        relay, so the pump receives no answer deltas and the text
        would reach the client only inside RUN_FINISHED.result.
        Emit it as one text message so clients building their
        conversation from TEXT_MESSAGE_* events still see the
        assistant's answer.  When the answer did stream, this is a
        no-op, so streamed answers are never duplicated.
        """
        if not text or self._answer_streamed:
            return
        self.on_stream_delta(text, "answer")
        self.close_open_message()

    # -- human_ask interrupt ----------------------------------------------

    def emit_human_ask(
        self,
        *,
        ask_id: str,
        message: str,
        choices: list[str],
        secret: bool,
        queue: Any = None,
        approval: dict[str, Any] | None = None,
    ) -> None:
        value: dict[str, Any] = {
            "askId": ask_id,
            "message": message,
            "choices": list(choices),
            "secret": bool(secret),
        }
        if approval is not None:
            # A tool confirmation, presented as an approval (the
            # SDK's can_use_tool surface) rather than a plain
            # question.  The arguments are masked and size-bounded
            # here, exactly like tool-call arguments, so a raw secret
            # never enters the event buffer.
            value["kind"] = "approval"
            value["toolName"] = str(approval.get("tool") or "")
            raw_args = approval.get("args")
            masked = mask_args(raw_args) if isinstance(raw_args, dict) else {}
            value["toolArgs"] = _bound_args(masked)
        else:
            value["kind"] = "question"
        with self._lock:
            # The turn blocks here; text after the answer belongs to a
            # new message, so close any open one first.
            self._close_open_message_locked()
            self.pending_ask = value
            # The waiting call's own queue, captured at emission: the
            # answer endpoint delivers into exactly this queue, never
            # into whatever ask happens to be registered globally by
            # the time the answer arrives.
            self._pending_queue = queue
            self._emit({"type": "CUSTOM", "name": "human_ask", "value": value})

    def clear_pending_ask(self) -> None:
        with self._lock:
            self.pending_ask = None
            self._pending_queue = None

    def deliver_answer(self, ask_id: str, answer: str) -> bool:
        """Put ``answer`` into the pending ask's own queue.

        Returns False when no ask with ``ask_id`` is pending or its
        queue is gone.  The answer text is never stored on the run or
        written to the event buffer.
        """
        with self._lock:
            pending = self.pending_ask
            if pending is None or pending.get("askId") != ask_id:
                return False
            queue = self._pending_queue
            if queue is None:
                return False
            self.pending_ask = None
            self._pending_queue = None
        try:
            queue.put(answer)
        except Exception:
            return False
        return True

    # -- PreToolUse hook interrupt -----------------------------------------

    @property
    def has_hooks(self) -> bool:
        return bool(self._hook_matchers)

    @property
    def has_context_hooks(self) -> bool:
        return bool(self._hook_points)

    def _await_answer(
        self, value: dict[str, Any], *, event_name: str
    ) -> tuple[str, Any]:
        """Emit one interrupt event and park until the client answers.

        Shared by the ``hook`` events (PreToolUse decisions, context
        consultations) and the ``tool_call`` event (client-declared
        tools): the value carries the wait's id under ``hookId`` or
        ``toolCallId``, and the answer endpoint delivers into the
        queue registered under that exact id.  Returns
        ``("answered", raw_answer)``, ``("timeout", None)``, or
        ``("cancelled", None)`` when the run was already cancelled
        (a cancellation during the wait arrives as an "answered"
        denial delivered by :meth:`cancel_pending_hooks`).
        """
        answer_id = str(value.get("hookId") or value.get("toolCallId") or "")
        answer_queue: queue.Queue = queue.Queue()
        with self._lock:
            if self._hooks_cancelled.is_set():
                return "cancelled", None
            self._close_open_message_locked()
            self._pending_hooks[answer_id] = answer_queue
            self._emit({"type": "CUSTOM", "name": event_name, "value": value})
        try:
            return "answered", answer_queue.get(timeout=self._hook_timeout_sec())
        except queue.Empty:
            return "timeout", None
        finally:
            with self._lock:
                self._pending_hooks.pop(answer_id, None)

    def run_context_hook(self, point: str, excerpt: str = "") -> str | None:
        """Ask the client for context at a declared context point.

        Bound as the engine's hook consultant.  Emits the same
        CUSTOM ``hook`` event as PreToolUse and waits for an answer
        carrying ``additionalContext``.  These points are advisory,
        the opposite of the PreToolUse gate: unanswered, cancelled,
        or malformed consultations all return None (no context) and
        the run proceeds — a missing answer must never trap a run
        over optional context.
        """
        if point not in self._hook_points:
            return None
        value: dict[str, Any] = {
            "kind": "hook",
            "point": point,
            "hookId": uuid4().hex,
        }
        if excerpt:
            value["prompt"] = excerpt[:500]
        status, answer = self._await_answer(value, event_name="hook")
        if status != "answered" or not isinstance(answer, dict):
            return None
        context = answer.get("additionalContext")
        if not isinstance(context, str) or not context:
            return None
        return context[:16384]

    def run_consult_hook(self, point: str, excerpt: str = "") -> str | None:
        """Dispatch one engine consultation to its point handler.

        Bound as the engine's hook consultant: the context points
        ask for context to inject, the Stop point asks whether the
        run should continue and returns the reason when it should.
        """
        if point == "Stop":
            return self.run_stop_hook(excerpt)
        return self.run_context_hook(point, excerpt)

    def run_stop_hook(self, excerpt: str = "") -> str | None:
        """Ask the client whether this run should continue.

        Emits the CUSTOM ``hook`` event at the Stop point with an
        excerpt of the final answer and waits for the client's
        verdict.  Only an explicit ``continue`` answer carrying a
        reason continues the run; ``stop``, no answer, cancellation,
        and malformed answers all return None and the run ends
        normally — like the context points, this consultation is
        advisory and fail-open, the opposite of the PreToolUse gate.
        """
        if "Stop" not in self._hook_points:
            return None
        value: dict[str, Any] = {
            "kind": "hook",
            "point": "Stop",
            "hookId": uuid4().hex,
        }
        if excerpt:
            value["response"] = excerpt[:500]
        status, answer = self._await_answer(value, event_name="hook")
        if status != "answered" or not isinstance(answer, dict):
            return None
        if answer.get("decision") != "continue":
            return None
        reason = answer.get("reason")
        if not isinstance(reason, str) or not reason:
            return None
        return reason[:2000]

    def _hook_timeout_sec(self) -> float:
        if self._hook_timeout is not None:
            return self._hook_timeout
        try:
            timeout = float(os.environ.get("UAGENT_HUMAN_ASK_TIMEOUT_SEC", "300"))
        except (TypeError, ValueError):
            timeout = 300.0
        return timeout if timeout > 0 else 300.0

    def run_pre_tool_hook(
        self, name: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Judge one tool call against this run's declared hooks.

        Bound as the tool dispatcher's hook responder for runs whose
        client declared PreToolUse hooks.  Returns None when no
        declared hook matches (the call proceeds untouched).  On a
        match, a CUSTOM ``hook`` event goes out and the call blocks
        until the client answers through the answer endpoint; the
        normalized decision (``behavior`` allow/deny, optional deny
        ``message``, optional ``updatedArgs``) is returned.  An
        unanswered hook denies on the interrupt timeout, exactly
        like an unanswered confirmation (fail-closed).
        """
        if not self._hook_matchers:
            return None
        if not any(
            matcher is None or matcher.search(name) for matcher in self._hook_matchers
        ):
            return None
        value: dict[str, Any] = {
            "kind": "hook",
            "point": "PreToolUse",
            "hookId": uuid4().hex,
            "toolName": name,
            "toolArgs": _bound_args(mask_args(args)),
        }
        status, decision = self._await_answer(value, event_name="hook")
        if status == "cancelled":
            # The run was cancelled before this call reached its
            # hook: deny at once instead of parking the (already
            # detached) worker thread on a wait nobody will answer.
            return {
                "behavior": "deny",
                "message": "the run was cancelled",
            }
        if status == "timeout":
            return {
                "behavior": "deny",
                "message": "PreToolUse hook timed out without an answer",
            }
        if not isinstance(decision, dict):
            return {"behavior": "deny", "message": "invalid hook decision"}
        behavior = decision.get("behavior")
        if behavior == "allow":
            normalized: dict[str, Any] = {"behavior": "allow"}
            updated = decision.get("updatedArgs")
            if isinstance(updated, dict):
                normalized["updatedArgs"] = updated
            return normalized
        if behavior == "deny":
            return {
                "behavior": "deny",
                "message": str(decision.get("message") or "denied by PreToolUse hook"),
            }
        return {"behavior": "deny", "message": "invalid hook decision"}

    def _deliver_pending_answer(self, answer_id: str, answer: Any) -> bool:
        """Put ``answer`` into the queue waiting under ``answer_id``.

        Returns False when nothing is waiting under that id.  The
        answer is handed to the waiting call as-is; the waiter
        validates it there.
        """
        with self._lock:
            answer_queue = self._pending_hooks.get(answer_id)
        if answer_queue is None:
            return False
        try:
            answer_queue.put(answer)
        except Exception:
            return False
        return True

    def deliver_hook_answer(self, hook_id: str, decision: Any) -> bool:
        """Deliver a client's hook decision to the waiting call."""
        return self._deliver_pending_answer(hook_id, decision)

    # -- client-declared (external) tools --------------------------------

    @property
    def has_external_tools(self) -> bool:
        return bool(self._external_tool_names)

    def run_external_tool(self, name: str, args: dict[str, Any]) -> str:
        """Carry one client-declared tool call to the client.

        Bound as the dispatcher's external-tool executor for runs
        whose client declared tools.  The call goes out as a CUSTOM
        ``tool_call`` event carrying the plain tool name and the
        call arguments (unmasked: the client executes the call, so
        it needs the real arguments), and the call blocks until the
        client answers through the answer endpoint with a result or
        an error.  Every failure — unanswered, cancelled, malformed
        — comes back as a tool-error text, so the run continues and
        the model sees the call fail, exactly like a built-in tool
        failing; only the client's own error text is its own.
        """
        if name not in self._external_tool_names:
            return f"[tool error] undeclared external tool: {name}"
        value: dict[str, Any] = {
            "kind": "tool_call",
            "toolCallId": uuid4().hex,
            "toolName": name,
            "toolArgs": dict(args),
        }
        status, answer = self._await_answer(value, event_name="tool_call")
        if status == "cancelled":
            return "[tool error] the run was cancelled"
        if status == "timeout":
            return "[tool error] the client did not answer the tool call in time"
        if not isinstance(answer, dict):
            return "[tool error] invalid tool answer"
        error = answer.get("error")
        if isinstance(error, str) and error:
            return f"[tool error] {error[:2000]}"
        if "result" not in answer:
            # A cancellation wakes every pending wait with a denial
            # (see cancel_pending_hooks); for a tool call that reads
            # as a cancellation, not a malformed answer.
            if answer.get("behavior") == "deny":
                return "[tool error] the run was cancelled"
            return "[tool error] invalid tool answer"
        result = answer["result"]
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)

    def deliver_tool_answer(self, tool_call_id: str, answer: Any) -> bool:
        """Deliver a client's tool result to the waiting call."""
        return self._deliver_pending_answer(tool_call_id, answer)

    def cancel_pending_hooks(self) -> None:
        """Wake every pending hook wait with a denial (run cancelled).

        Cancelling a run cancels its asyncio task, but the turn runs
        in a worker thread (``asyncio.to_thread``), which cancellation
        does not stop: a hook wait would otherwise sit out its full
        timeout (300 seconds by default), holding the turn — and, with
        the session store attached, the session-attach lock — long
        after the run's terminal event went out.  Waking the waits
        with a denial lets the detached thread unwind promptly, and
        the cancelled flag makes any later hook call on this run deny
        at once instead of parking the thread again.  Registration
        and this snapshot both happen under ``self._lock`` (and the
        flag is checked under the same lock), so a hook call racing
        the cancellation either is woken here or sees the flag.
        """
        with self._lock:
            self._hooks_cancelled.set()
            queues = list(self._pending_hooks.values())
            self._pending_hooks.clear()
        for answer_queue in queues:
            try:
                answer_queue.put(
                    {"behavior": "deny", "message": "the run was cancelled"}
                )
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Run registry (one per process; the A2A server module owns the runs)
# ---------------------------------------------------------------------------

_RUNS: dict[str, AguiRun] = {}
_RUNS_LOCK = threading.Lock()


def register_run(run: AguiRun) -> AguiRun:
    with _RUNS_LOCK:
        # A reused (finished) runId moves to the end: the registry's
        # order is registration order, which both eviction and
        # active_runs_by_thread rely on.
        _RUNS.pop(run.run_id, None)
        _RUNS[run.run_id] = run
        while len(_RUNS) > _RUN_REGISTRY_MAX:
            # Only finished runs are evicted: dropping a run that is
            # still executing or waiting for an answer would orphan
            # its turn (its replay/answer/cancel endpoints would 404
            # and a pending human_ask could never be answered).  When
            # every registered run is still active the registry grows
            # past the cap instead.
            oldest_finished = next(
                (run_id for run_id, item in _RUNS.items() if item.finished),
                None,
            )
            if oldest_finished is None:
                break
            _RUNS.pop(oldest_finished)
    return run


def get_run(run_id: str) -> AguiRun | None:
    with _RUNS_LOCK:
        return _RUNS.get(run_id)


def active_run_for_task(task_id: str) -> AguiRun | None:
    """The still-running run executing ``task_id``, if any.

    Background-job notices are routed by owning task: the run
    registered for the task receives them while it is active.
    When one task somehow has more than one such run, the most
    recently registered one wins (the same rule
    :func:`active_runs_by_thread` applies per thread).
    """
    if not task_id:
        return None
    with _RUNS_LOCK:
        found: AguiRun | None = None
        for run in _RUNS.values():  # registration order
            if run.task_id == task_id and not run.finished:
                found = run
        return found


def active_runs_by_thread() -> dict[str, str]:
    """threadId -> runId of the run still running on that thread.

    A run counts until its terminal event (RUN_FINISHED / RUN_ERROR)
    is in its buffer, queued runs included.  When one thread has more
    than one such run, the most recently registered one wins.  Read
    from the registry only; finished runs are irrelevant here, so the
    registry's eviction of finished runs cannot hide a running one.
    """
    with _RUNS_LOCK:
        active: dict[str, str] = {}
        for run in _RUNS.values():  # registration order
            if not run.finished:
                active[run.thread_id] = run.run_id
        return active


# ---------------------------------------------------------------------------
# Display channel pump
# ---------------------------------------------------------------------------


def pump_display_channel(
    channel: DisplayChannel, run: AguiRun, stop_event: threading.Event
) -> None:
    """Move stream deltas from a run's display channel into its buffer.

    Runs on its own thread for the duration of the turn.  On stop, the
    channel is drained so no delta posted before the turn ended is
    lost.
    """
    while not stop_event.is_set():
        event = channel.take(timeout=0.05)
        if isinstance(event, StreamDelta):
            try:
                run.on_stream_delta(event.text, event.kind)
            finally:
                channel.note_stream_rendered()
    while True:
        delta = channel.take_stream_nowait()
        if delta is None:
            return
        try:
            run.on_stream_delta(delta.text, delta.kind)
        finally:
            channel.note_stream_rendered()


# ---------------------------------------------------------------------------
# human_ask watcher
# ---------------------------------------------------------------------------


class HumanAskWatcher(threading.Thread):
    """Mirror the process-global human_ask state into CUSTOM events.

    The human_ask tool registers a fresh per-call queue and its
    question on the process-global core module and blocks until an
    answer is put into that queue.  This watcher polls that state
    while its run is active:

    - A question is identified by its queue object, not by the
      active flag's rising edge, so two successive asks whose
      inactive gap falls between polls are still told apart.
    - The ask's registered owner must be this run.  With a
      concurrency limit above one, two runs can be executing at the
      same time; the owner token the asking turn published with the
      ask (see :func:`bind_external_interrupt`) is what tells them
      apart, so one run's client can never answer — and thereby
      authorize — another run's confirmation.  A run queued behind
      the concurrency semaphore is never an ask's owner, so it never
      adopts another task's question either.
    - Ownership is the only gate: an owned ask is mirrored even
      before this run has produced any stream or tool activity.
      A parallel-safe tool that needs confirmation executes (and
      blocks on the answer) before its tool-start event, and a
      non-streaming turn produces no deltas before its tools run,
      so requiring prior activity would strand exactly those
      approvals until they timed out and were denied.
    - The ask state is read as one snapshot under the human_ask
      registration lock, so the fields of two different asks can
      never be mixed into a single event.
    - The emitted ask captures its queue; the answer endpoint
      delivers into that exact queue (see
      :meth:`AguiRun.deliver_answer`).  The answer text itself is
      never read here.
    """

    def __init__(self, run: AguiRun, *, poll_interval: float = 0.1) -> None:
        super().__init__(name=f"agui-ask-watch-{run.run_id[:8]}", daemon=True)
        self._run = run
        self._poll_interval = poll_interval
        self._stop_event = threading.Event()
        # The queue object of the last question this watcher emitted.
        # Holding the reference also keeps its identity stable (an
        # id() could be recycled after garbage collection).
        self._seen_queue: Any = None

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        from .. import core as core_mod

        while not self._stop_event.is_set():
            try:
                self._poll_once(core_mod)
            except Exception:
                pass
            self._stop_event.wait(self._poll_interval)

    def _poll_once(self, core_mod: Any) -> None:
        # Snapshot the whole ask state under the registration lock.
        # The asking thread mutates these fields under the same lock
        # (registration and cleanup), so without it a poll could pass
        # the ownership check for one run's ask and then read the
        # next ask's message and approval arguments — presenting one
        # run's approval details in another run's stream, with an
        # answer queue that no longer matches what is displayed.
        import contextlib

        lock = getattr(core_mod, "human_ask_lock", None)
        with lock if lock is not None else contextlib.nullcontext():
            active = bool(getattr(core_mod, "human_ask_active", False))
            queue = getattr(core_mod, "human_ask_queue", None)
            owner = getattr(core_mod, "human_ask_owner", None)
            confirmation = getattr(core_mod, "human_ask_confirmation", None)
            message = str(getattr(core_mod, "human_ask_message", "") or "")
            choices = [
                str(choice)
                for choice in (getattr(core_mod, "human_ask_choices", None) or [])
            ]
            secret = bool(getattr(core_mod, "human_ask_is_password", False))
        if not active:
            if self._seen_queue is not None:
                self._seen_queue = None
                self._run.clear_pending_ask()
            return
        if queue is None or queue is self._seen_queue:
            # No queue registered yet, or the same question is still
            # waiting: nothing new to emit.
            return
        if owner is not self._run:
            # The waiting question was registered by a different run
            # (or by no AG-UI run at all): another run executing at
            # the same time — or one still queued behind the
            # concurrency semaphore — must not present it as its own
            # approval, because its client's answer would land in
            # this queue.  Leave it unseen so this run's own later
            # question (a different queue object) is still picked up.
            # Ownership alone decides: an owned ask is emitted even
            # if this run has not produced any stream or tool
            # activity yet (see the class docstring).
            return
        self._seen_queue = queue
        self._run.emit_human_ask(
            ask_id=uuid4().hex,
            message=message,
            choices=choices,
            secret=secret,
            queue=queue,
            approval=confirmation if isinstance(confirmation, dict) else None,
        )
