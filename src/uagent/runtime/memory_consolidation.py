"""Background consolidation of long-term memory from conversation logs.

The conversational agent saves durable notes as they come up, but some
are missed. This pass re-reads the conversation in a background thread
(the same shape as profile learning, ``run_profiling_async``), asks the
model for durable facts, decisions and commitments, and saves them
through the checked save path with ``source="consolidation"``.

The pass fires when history is compressed, and — so ordinary sessions
that never grow long enough to compress are covered too — when a
session ends: on a session switch (the outgoing conversation is
consolidated before it is replaced) and at startup, where the newest
previous session in the same project is caught up once from its stored
messages if the process exited before any switch happened. Session-end
passes are gated on a minimum of user turns and a per-session
watermark, so an unchanged session never costs a second provider call.

Two boundaries keep the pass safe:

- It only runs under the local identity. The checked save path writes
  to the legacy unscoped store, which is fenced to local mode; scoped
  Web memory is written through the agent tools instead. The startup
  catch-up likewise only selects stored sessions with no Web
  principal or room binding: a store attach can happen before any
  turn identity exists, so the selection itself enforces the fence.
- It can never resurrect a forgotten note. Saves carry a
  content-derived ``source_id``, and the checked save path refuses
  background sources whose content matches a tombstone.

Saved counts are kept in a small state file next to the memory file
and surfaced once, the next time a session prints pending memory
notices. Opt out with ``UAGENT_MEMORY_CONSOLIDATION=0`` (or the master
``UAGENT_MEMORY=0``).

Each pass also runs the memory expiry step (``memory_expiry``):
unpinned records unused for 90 days are marked expired and surfaced
through the same pending notices. Opt out of expiry alone with
``UAGENT_MEMORY_EXPIRY=0``. After the extraction save, each pass
also runs the duplicate cleanup (``memory_dedup``, stage 3 of the
same design): candidate pairs narrowed deterministically within a
scope are judged by the model, and duplicates are merged into a
survivor with the loser marked superseded. Opt out of the cleanup
alone with ``UAGENT_MEMORY_DEDUP=0``.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from ..env_utils import env_get

_MAX_NOTES_PER_PASS = 5
_STATE_FILE_NAME = "memory_consolidation_state.json"
_MIN_USER_TURNS_FOR_SESSION_END = 1
_SAVE_ERROR_MESSAGE = "consolidation save failed: memory backend error"

# Sessions with a consolidation pass already in flight, by session id.
# Guards the session-end triggers (switch / startup catch-up) and the
# compression hook from piling duplicate provider calls onto the same
# conversation.
_in_flight_lock = threading.Lock()
_in_flight_sessions: set[str] = set()

# Newest snapshot offered for a session whose pass is already running,
# by session id: (messages, core, session_id, project). A trigger that
# arrives mid-pass must not be dropped — the running worker only sees
# its older snapshot, and once it records the watermark the newer
# turns may never get another trigger. The follow-up pass runs when
# the current one finishes; the coverage check inside the launch
# still suppresses it if nothing actually changed.
_pending_snapshots: dict[
    str, tuple[list[dict[str, Any]], Any, str, str | None, bool]
] = {}

# Serializes read-modify-write cycles on the state file: pending-notice
# accounting runs on worker threads while session-end watermarks are
# marked on foreground threads, and unsynchronized cycles lose updates.
_state_lock = threading.Lock()

_EXTRACTION_PROMPT = (
    "You are a memory consolidation agent. Analyze the conversation log "
    "and extract facts about the user that are worth keeping in "
    "long-term memory across sessions:\n"
    "- durable personal facts (who they are, where they live or work, "
    "the people and projects that matter to them)\n"
    "- decisions they made and commitments they took on\n\n"
    "Do NOT include preferences, habits or constraints (those belong "
    "to the user profile, not long-term memory).\n"
    "Do NOT include one-off task details, temporary questions, "
    "chit-chat, or sensitive credentials.\n"
    "Only include facts the user themselves stated or clearly "
    "confirmed.\n"
    "When the user explicitly asked for something to be remembered, "
    "prioritize that content.\n"
    "Write each note as one short sentence in the same language as "
    "the conversation.\n"
    "You MUST respond ONLY with a valid JSON object matching this "
    "schema:\n"
    '{"notes": ["string"]}\n'
    'If nothing is worth keeping, respond with {"notes": []}.'
)


def consolidation_enabled() -> bool:
    """Whether the background consolidation pass is active."""
    master = (env_get("UAGENT_MEMORY") or "").strip().lower()
    if master in ("0", "false", "no", "off"):
        return False
    value = (env_get("UAGENT_MEMORY_CONSOLIDATION") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def consolidation_source_id(note: str) -> str:
    """Stable origin id for one consolidated note (content-derived)."""
    digest = hashlib.sha256(str(note).encode("utf-8")).hexdigest()
    return f"consolidation:{digest}"


def save_consolidation_notes(
    notes: list[str], *, owner: str = "", project: str = ""
) -> int:
    """Save extracted notes through the checked save path.

    Returns how many notes were newly saved. Duplicates, secrets and
    notes matching a tombstone are refused by the save path itself.
    ``owner``/``project`` pin the scope captured when the pass was
    launched; the save path would otherwise resolve the project at
    save time (from the process CWD) and could file the notes under
    whatever project is current when the background thread finishes.

    Raises RuntimeError when the memory backend failed to store at
    least one note (``reason="error"`` from the save path), so the
    caller can leave the session eligible for a later retry instead
    of marking it consolidated. Deliberate refusals (duplicate,
    secret, tombstone) do not raise: that work is done.
    """
    from ..tools.long_memory import save_long_memory

    saved_texts: list[str] = []
    had_error = False
    for raw in notes[:_MAX_NOTES_PER_PASS]:
        note = str(raw or "").strip()
        if not note:
            continue
        result = save_long_memory(
            note,
            owner=owner,
            project=project,
            source="consolidation",
            source_id=consolidation_source_id(note),
        )
        if result.get("saved"):
            saved_texts.append(note)
        elif result.get("reason") == "error":
            had_error = True
    saved = len(saved_texts)
    if saved:
        _record_pending_notice(saved_texts)
    if had_error:
        raise RuntimeError(_SAVE_ERROR_MESSAGE)
    return saved


def run_memory_consolidation_async(
    messages: list[dict[str, Any]],
    core: Any,
    *,
    session_id: str = "",
    project: str | None = None,
    span_only: bool = False,
) -> None:
    """Run one consolidation pass over ``messages`` in a background thread.

    ``session_id`` names the session the messages belong to when the
    caller is a session-end trigger: a per-session watermark in the
    state file then suppresses repeat passes over an unchanged
    session. When the caller supplies no id (the compression
    trigger), it is resolved from the active session store id, or
    the log session id, and used the same way — a completed
    compression pass marks its session covered, so ending the
    session right afterwards does not extract the same content a
    second time. The watermark is recorded only after a pass
    completes — a failed or interrupted pass leaves the session
    eligible, so a later trigger (typically the startup catch-up)
    can retry it. While a pass runs, an in-flight entry keyed by
    session id keeps a burst of triggers (switch, startup,
    compression) from queueing duplicate provider calls for the
    same conversation.

    ``span_only`` is the boundary-trigger shape (run completion,
    idle-gap resume): the worker extracts from just the span since
    the session watermark instead of the whole conversation, so a
    pass at every boundary stays proportional to what is new. The
    watermark still advances over the full list. A span holding no
    user turn has nothing the user stated, so no pass is launched.

    ``project`` pins the memory project the notes belong to when the
    caller captured it earlier (a session switch rebinds the workdir
    before the pass would otherwise resolve it); ``None`` resolves
    the project here, on the calling thread, before the pass is
    queued or launched.
    """
    if not consolidation_enabled():
        return
    if not messages:
        return
    try:
        from .identity_context import current_turn_is_local

        if not current_turn_is_local():
            return
    except Exception:
        return
    # Resolve the session identity once and use it for in-flight
    # tracking, the coverage check and the watermark alike. The
    # compression trigger supplies no explicit id, but the pass still
    # belongs to the active session: leaving the watermark unrecorded
    # would make a later session-end trigger extract the same
    # content a second time. The chain matches
    # run_session_end_consolidation so both triggers agree on the id.
    resolved_session_id = (
        session_id
        or str(getattr(core, "_session_store_active_id", "") or "")
        or str(getattr(core, "SESSION_ID", "") or "")
    )
    span_start = 0
    if span_only:
        span_start = _span_start(resolved_session_id, messages)
        if _user_turn_count(messages[span_start:]) < 1:
            # Nothing the user stated since the watermark (an empty
            # span, or assistant/tool output only): no pass.
            return
    flight_key = resolved_session_id
    # Resolve the memory scope now, on the calling thread: the worker
    # runs later, and a snapshot queued while a pass runs launches
    # after the user may have moved to another directory. Resolving
    # at launch time would save the original conversation's facts
    # into the wrong project.
    owner = ""
    if project is None:
        project = ""
        try:
            from .memory_scope import resolve_memory_owner, resolve_memory_project

            owner = resolve_memory_owner()
            project = resolve_memory_project()
        except Exception:
            owner = ""
            project = ""
    else:
        try:
            from .memory_scope import resolve_memory_owner

            owner = resolve_memory_owner()
        except Exception:
            owner = ""
    with _in_flight_lock:
        if flight_key and flight_key in _in_flight_sessions:
            # A pass for this session is already running on an older
            # snapshot. Keep the newest snapshot offered meanwhile and
            # let the tracked worker launch it when it finishes,
            # instead of dropping the newer turns on the floor.
            try:
                snapshot = json.loads(json.dumps(messages))
            except Exception:
                snapshot = None
            if snapshot is not None:
                # Always keep the newest offer. A later snapshot can
                # be shorter than an earlier one when history
                # compression intervened, so length is not recency:
                # comparing lengths would discard the newer
                # conversation, including turns added after the
                # compression.
                _pending_snapshots[flight_key] = (
                    snapshot,
                    core,
                    resolved_session_id,
                    project,
                    span_only,
                )
            return
        if resolved_session_id and _session_is_covered(resolved_session_id, messages):
            return
        if flight_key:
            _in_flight_sessions.add(flight_key)
    # Deep copy messages to avoid thread-safety issues with the main loop
    try:
        messages_copy = json.loads(json.dumps(messages))
    except Exception:
        with _in_flight_lock:
            _in_flight_sessions.discard(flight_key)
        return
    thread = threading.Thread(
        target=_run_worker_tracked,
        args=(messages_copy, core, owner, project, flight_key),
        kwargs={
            "session_id": resolved_session_id,
            "extract_messages": messages_copy[span_start:],
        },
        daemon=True,
    )
    try:
        thread.start()
    except Exception:
        with _in_flight_lock:
            _in_flight_sessions.discard(flight_key)
        raise


def _run_worker_tracked(
    messages: list[dict[str, Any]],
    core: Any,
    owner: str,
    project: str,
    flight_key: str,
    *,
    session_id: str = "",
    extract_messages: list[dict[str, Any]] | None = None,
) -> None:
    """Run the consolidation worker and release its in-flight slot.

    The session watermark is recorded here, after the worker reports
    a completed pass — never at launch — so a pass that failed or was
    cut short does not suppress the session's retry. The worker reads
    ``extract_messages`` when the caller sliced a span out of
    ``messages``; the watermark always covers the full ``messages``.
    """
    try:
        try:
            completed = bool(
                _consolidation_worker(
                    extract_messages if extract_messages is not None else messages,
                    core,
                    owner,
                    project,
                )
            )
        except Exception:
            completed = False
        if completed and session_id:
            _mark_session_consolidated(session_id, messages)
    finally:
        pending: tuple[list[dict[str, Any]], Any, str, str | None, bool] | None = None
        if flight_key:
            with _in_flight_lock:
                _in_flight_sessions.discard(flight_key)
                pending = _pending_snapshots.pop(flight_key, None)
        if pending is not None:
            # A newer snapshot arrived while this pass ran. Launch it
            # now; the coverage check at launch drops it if the pass
            # that just finished already covered the same content.
            p_messages, p_core, p_session_id, p_project, p_span_only = pending
            try:
                run_memory_consolidation_async(
                    p_messages,
                    p_core,
                    session_id=p_session_id,
                    project=p_project,
                    span_only=p_span_only,
                )
            except Exception:
                pass


def _user_turn_count(messages: list[dict[str, Any]]) -> int:
    return sum(
        1
        for message in messages or []
        if isinstance(message, dict) and message.get("role") == "user"
    )


def run_session_end_consolidation(
    messages: list[dict[str, Any]],
    core: Any,
    *,
    session_id: str = "",
    project: str | None = None,
) -> None:
    """Consolidate a session that is ending (switch or startup catch-up).

    Session-end triggers stay cheap: disabled and trivial sessions
    return before any copying, and the per-session watermark in
    :func:`run_memory_consolidation_async` keeps an unchanged session
    from costing a second provider call. ``project`` pins the memory
    project when the caller captured it before a context switch.
    """
    if not consolidation_enabled():
        return
    if _user_turn_count(messages) < _MIN_USER_TURNS_FOR_SESSION_END:
        return
    sid = (
        session_id
        or str(getattr(core, "_session_store_active_id", "") or "")
        or str(getattr(core, "SESSION_ID", "") or "")
    )
    if not sid:
        return
    run_memory_consolidation_async(messages, core, session_id=sid, project=project)


def run_boundary_consolidation(
    messages: list[dict[str, Any]],
    core: Any,
    *,
    session_id: str = "",
    project: str | None = None,
) -> None:
    """Consolidate at a conversation boundary (a run completing).

    Sessions too short to compress or end cleanly still produce
    durable facts; waiting for compression or session end loses
    them. A boundary pass extracts only the span since the session
    watermark, so firing at every run completion stays cheap, and
    the watermark machinery keeps repeats over an unchanged span
    from costing a provider call.
    """
    if not consolidation_enabled():
        return
    run_memory_consolidation_async(
        messages, core, session_id=session_id, project=project, span_only=True
    )


def idle_gap_seconds() -> float:
    """Idle gap after which a new turn first closes the old span.

    Mirrors the server-compaction idle idea (and its 10-minute
    default): a session resumed after a long pause treats the pause
    as a boundary. ``UAGENT_MEMORY_IDLE_GAP_MIN`` overrides it.
    """
    raw = (env_get("UAGENT_MEMORY_IDLE_GAP_MIN") or "").strip()
    try:
        minutes = float(raw) if raw else 10.0
    except ValueError:
        minutes = 10.0
    return max(0.0, minutes) * 60.0


def note_turn_activity(session_id: str, *, now: float | None = None) -> None:
    """Record that a turn just ended in ``session_id``.

    This is the clock the idle-gap trigger measures from. It lives
    in the same per-session state entry as the watermark; recording
    it never marks anything covered.

    Only local turns record it: the idle-gap pass it feeds runs only
    for the local identity, so a remote (Web/A2A) turn would just add
    an unused entry to the shared state file at every turn.
    """
    if not session_id:
        return
    try:
        from .identity_context import current_turn_is_local

        if not current_turn_is_local():
            return
    except Exception:
        return
    try:
        with _state_lock:
            state = _load_state()
            sessions = state.get("sessions")
            if not isinstance(sessions, dict):
                sessions = {}
            entry = sessions.get(session_id)
            if not isinstance(entry, dict):
                entry = {}
            entry["last_turn_at"] = float(now if now is not None else time.time())
            sessions[session_id] = entry
            state["sessions"] = sessions
            _write_state(state)
    except Exception:
        pass


def _last_turn_at(session_id: str) -> float:
    try:
        sessions = _load_state().get("sessions")
        if isinstance(sessions, dict):
            entry = sessions.get(session_id)
            if isinstance(entry, dict):
                return float(entry.get("last_turn_at") or 0.0)
    except Exception:
        pass
    return 0.0


def run_idle_gap_consolidation(
    messages: list[dict[str, Any]],
    core: Any,
    *,
    session_id: str = "",
    project: str | None = None,
    now: float | None = None,
) -> bool:
    """Consolidate the previous span when a turn starts after a gap.

    The boundary counterpart for sessions whose last turn never got
    its completion pass (the process went away, the pass failed):
    when the previous turn ended at least the idle gap ago and the
    conversation still holds an uncovered span, run the boundary
    pass over it now. Returns whether a pass was launched.

    Callers run this at turn start, after the incoming user message
    has already been appended to ``messages``. That message is the
    new, unfinished turn — not part of the previous span — so the
    coverage check and the extraction both run over the snapshot
    ending just before it. Extracting it here would advance the
    watermark over the incoming turn, and the completion pass for
    this exchange would then skip its assistant/tool output because
    the remaining span holds no user turn.
    """
    if not consolidation_enabled():
        return False
    sid = (
        session_id
        or str(getattr(core, "_session_store_active_id", "") or "")
        or str(getattr(core, "SESSION_ID", "") or "")
    )
    if not sid:
        return False
    last = _last_turn_at(sid)
    if not last:
        return False
    current = float(now if now is not None else time.time())
    if current - last < idle_gap_seconds():
        return False
    previous = messages
    if (
        previous
        and isinstance(previous[-1], dict)
        and previous[-1].get("role") == "user"
    ):
        previous = previous[:-1]
    if not previous:
        return False
    if _session_is_covered(sid, previous):
        return False
    if _user_turn_count(previous[_span_start(sid, previous) :]) < 1:
        # The uncovered span holds nothing the user stated (an
        # assistant-only addition): leave it for the completion pass
        # of the incoming turn, which joins it with a user turn.
        return False
    run_boundary_consolidation(previous, core, session_id=sid, project=project)
    return True


def on_turn_completed(messages: list[dict[str, Any]], core: Any) -> None:
    """Turn-end wiring shared by every entry point.

    Fires the boundary consolidation pass for the finished turn and
    restarts the session's idle-gap clock. Best-effort: a failure
    here must never disturb the turn's own outcome.

    A turn the user stopped is not a completed boundary: its span
    is unfinished, so no extraction pass runs over it (the provider
    call that pass would make also must not follow a Stop the user
    just issued). The span stays uncovered, so a later boundary —
    the next completed turn, or an idle-gap resume — can still
    close it. The idle-gap clock still restarts: the stopped turn
    did end here.

    A turn that ended on a provider error is skipped the same way:
    the extraction pass would call the same provider right after it
    failed, and the span is left uncovered for the next boundary.
    Turns stopped by the loop guard or the tool-round limit still
    count: their work happened and may hold durable facts.

    With consolidation disabled the wiring does nothing at all —
    not even the clock write: opting out must not create or update
    the consolidation state file.
    """
    if not consolidation_enabled():
        return
    try:
        reason = str(getattr(core, "_last_round_reason", "") or "")
        if reason not in ("interrupted", "cancelled", "error"):
            run_boundary_consolidation(messages, core)
    except Exception:
        pass
    try:
        sid = str(getattr(core, "_session_store_active_id", "") or "") or str(
            getattr(core, "SESSION_ID", "") or ""
        )
        note_turn_activity(sid)
    except Exception:
        pass


def on_turn_started(messages: list[dict[str, Any]], core: Any) -> None:
    """Turn-start wiring: close an idle-separated previous span."""
    try:
        run_idle_gap_consolidation(messages, core)
    except Exception:
        pass


def run_startup_consolidation(
    core: Any, store: Any, *, current_session_id: str = ""
) -> None:
    """Catch up the previous session when a session store attaches.

    Sessions that ended because the process exited (or crashed) never
    hit the switch trigger; the newest other session in the same
    project that still needs a pass is consolidated once, from its
    stored messages, the next time a store attaches. Only one pass
    runs per startup — in the normal chain each startup handles the
    session right before it — and only local sessions qualify: rows
    bound to a Web principal or a room are skipped, since their
    content belongs to that identity, not to the local memory owner.
    A newer session with too few turns to consolidate, or one
    already covered, must not hide an older conversation whose
    startup pass failed: the scan continues past such rows instead
    of stopping at the first one. Everything here is best-effort.

    The scan runs on a daemon thread: the store reads are only "a
    few" on a healthy disk, but on a slow one they take seconds to
    minutes, and a session-store attach must not stall startup on
    them. If the process exits before the scan finishes, nothing is
    recorded and the next startup retries the same session. The
    destination memory project is captured before the thread starts
    for the same reason: a workdir switch while the scan is still
    running must not redirect the previous session's notes into the
    new workspace's memory.
    """
    try:
        if not consolidation_enabled() or store is None:
            return
    except Exception:
        return
    project = ""
    try:
        from .memory_scope import resolve_memory_project

        project = resolve_memory_project()
    except Exception:
        project = ""
    thread = threading.Thread(
        target=_run_startup_consolidation_scan,
        args=(core, store),
        kwargs={"current_session_id": current_session_id, "project": project},
        name="uag-startup-consolidation",
        daemon=True,
    )
    thread.start()


def _run_startup_consolidation_scan(
    core: Any, store: Any, *, current_session_id: str = "", project: str = ""
) -> None:
    try:
        # Filter candidates by the current session's stored project —
        # the workspace identifier the session rows actually carry.
        # resolve_memory_project() is the *destination* namespace for
        # extracted notes and may be overridden (UAGENT_MEMORY_PROJECT)
        # to a value no session row carries, so filtering on it would
        # skip every previous session.
        session_project = ""
        try:
            current_row = (
                store.get_session(current_session_id) if current_session_id else None
            )
            if isinstance(current_row, dict):
                session_project = str(current_row.get("project") or "")
        except Exception:
            session_project = ""
        if not session_project:
            session_project = project
        if not session_project:
            try:
                from .memory_scope import resolve_memory_project

                session_project = resolve_memory_project()
            except Exception:
                return
        rows = store.list_sessions()
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("session_id") or "")
            if not sid or sid == current_session_id:
                continue
            if str(row.get("entry_point") or "") == "sub-agent":
                continue
            if (
                str(row.get("principal_id") or "").strip()
                or str(row.get("room_id") or "").strip()
            ):
                # Sessions bound to a Web principal or a room belong to
                # that identity, not to the local owner. The store can
                # be attached (e.g. by the Web server) before any turn
                # identity exists, so the local-identity check inside
                # the pass cannot see this boundary — enforce it here.
                continue
            if str(row.get("project") or "") != session_project:
                # A newer session from another project must not hide an
                # older unconsolidated session of this project.
                continue
            messages = store.list_messages(sid) or []
            # Keep searching past sessions that need no pass: one with
            # too few turns to consolidate, or one already covered,
            # must not hide an older conversation whose startup pass
            # failed or never ran.
            if _user_turn_count(messages) < _MIN_USER_TURNS_FOR_SESSION_END:
                continue
            if _session_is_covered(sid, messages):
                continue
            run_session_end_consolidation(
                messages, core, session_id=sid, project=project or None
            )
            return
    except Exception:
        pass


def _consolidation_worker(
    messages: list[dict[str, Any]],
    core: Any,
    owner: str = "",
    project: str = "",
) -> bool:
    """Background worker: extract durable notes and save them.

    Returns True when the pass ran to completion — including when it
    found nothing worth saving — so the caller may record the session
    watermark. Returns False when the pass could not really run (no
    provider client, the extraction call failed, or the memory
    backend failed to store the extracted notes), leaving the
    session eligible for a later retry.
    """
    try:
        # Expiry rides along with the pass (forgetting design, stage
        # 2): it needs no provider, so it runs before the client is
        # even built, and its own failures never affect the pass.
        try:
            from .memory_expiry import run_expiry_pass

            run_expiry_pass()
        except Exception:
            pass
        from ..profile_manager import _llm_simple_text, _sanitize_log_for_profiling
        from ..providers import util_providers

        provider, client, model_name = util_providers.make_client(core)
        if not client:
            return False
        sanitized_log = _sanitize_log_for_profiling(messages)
        if not sanitized_log.strip():
            return True
        raw_response = _llm_simple_text(
            provider=provider,
            client=client,
            model_name=model_name,
            system_prompt=_EXTRACTION_PROMPT,
            user_prompt=f"CONVERSATION LOG:\n{sanitized_log}",
            max_tokens=1200,
            temperature=0.0,
        )
        notes = _parse_notes(raw_response)
        if notes is None:
            # The provider did not return a usable extraction result.
            # Treat the pass as failed so the session stays eligible
            # for a later retry instead of being watermarked as done.
            return False
        if notes:
            save_consolidation_notes(notes, owner=owner, project=project)
        # Duplicate cleanup rides the same pass (forgetting design,
        # stage 3): unlike expiry it needs the provider client, so it
        # runs here, after the extraction save — and also when the
        # extraction found nothing, as long as a client exists. Its
        # own failures never change the pass outcome.
        try:
            from .memory_dedup import run_dedup_pass

            run_dedup_pass(provider, client, model_name)
        except Exception:
            pass
        return True
    except Exception:
        # Fail silently in background thread to avoid interrupting the user
        return False


def _parse_notes(raw_response: str) -> list[str] | None:
    """Parse the extraction response into a list of note strings.

    Returns None when the response is not a usable extraction result
    (empty, malformed or truncated JSON, or a payload without a
    ``notes`` list), so the caller can treat the pass as failed and
    leave the session eligible for a later retry. A well-formed
    response with no notes returns an empty list: the model looked
    and found nothing, so that pass is done.
    """
    cleaned = str(raw_response or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        payload = json.loads(cleaned)
    except Exception:
        return None
    items = payload.get("notes") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return None
    return [
        str(item).strip()
        for item in items
        if isinstance(item, str) and str(item).strip()
    ]


def _state_path() -> Path:
    from ..tools.long_memory import get_memory_file_path

    return Path(get_memory_file_path()).expanduser().parent / _STATE_FILE_NAME


def _load_state() -> dict[str, Any]:
    try:
        payload = json.loads(_state_path().read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


_REPLACE_ATTEMPTS = 5
_REPLACE_RETRY_DELAY = 0.02


def _write_state(state: dict[str, Any]) -> None:
    """Write the state file so a reader never sees a partial file.

    The file is rewritten at every turn end (the idle-gap clock), and
    a torn file reads back as ``{}`` — which would drop every session
    watermark and the pending save notices at the next write. The
    payload goes to a temporary file in the same directory and
    replaces the state file in one step. On Windows the replace can
    fail briefly while another process has the file open for reading,
    so it is retried; if it still fails, the direct write of before is
    used rather than losing the update.
    """
    try:
        path = _state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = time.time()
        payload = json.dumps(state)
    except Exception:
        return
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{_STATE_FILE_NAME}.", suffix=".tmp", dir=str(path.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(tmp_name, path)
                tmp_name = ""
                return
            except PermissionError:
                if attempt + 1 < _REPLACE_ATTEMPTS:
                    time.sleep(_REPLACE_RETRY_DELAY)
    except Exception:
        pass
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except Exception:
                pass
    try:
        path.write_text(payload, encoding="utf-8")
    except Exception:
        pass


def _tail_fingerprint(messages: list[dict[str, Any]]) -> str:
    """Short fingerprint of a conversation's last message.

    Coverage cannot be a bare message count: history compression
    replaces older messages with a summary, so a resumed session can
    hold new turns in a *shorter* list whose length falls below the
    recorded count. The tail survives compression (recent messages
    are kept verbatim), so a changed tail means new content arrived
    even when the count went down.
    """
    if not messages:
        return ""
    try:
        payload = json.dumps(messages[-1], sort_keys=True, default=str)
    except Exception:
        return ""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _session_is_covered(session_id: str, messages: list[dict[str, Any]]) -> bool:
    """Whether a completed pass already covered this conversation state.

    Covered means the recorded count reaches the current length AND
    the tail fingerprint matches — a list that shrank through history
    compression but gained new turns has a different tail and is not
    covered. Entries without a fingerprint do not count as coverage.
    """
    try:
        sessions = _load_state().get("sessions")
        if isinstance(sessions, dict):
            entry = sessions.get(session_id)
            if isinstance(entry, dict):
                if int(entry.get("count") or 0) < len(messages):
                    return False
                tail = str(entry.get("tail") or "")
                return bool(tail) and tail == _tail_fingerprint(messages)
    except Exception:
        pass
    return False


def _span_start(session_id: str, messages: list[dict[str, Any]]) -> int:
    """Index where the not-yet-consolidated span of a session begins.

    The watermark entry records how many messages a completed pass
    covered and the fingerprint of the last one. When the message at
    that boundary is still the recorded one, everything before it is
    the same conversation the pass saw, so the span is what follows.
    Anything else — no entry, a list history compression reshaped, a
    boundary that no longer matches — falls back to 0 (the whole
    list), the same conservative shape as the coverage check.
    """
    if not session_id or not messages:
        return 0
    try:
        sessions = _load_state().get("sessions")
        if not isinstance(sessions, dict):
            return 0
        entry = sessions.get(session_id)
        if not isinstance(entry, dict):
            return 0
        count = int(entry.get("count") or 0)
        tail = str(entry.get("tail") or "")
        if count <= 0 or not tail or count > len(messages):
            return 0
        if _tail_fingerprint(messages[count - 1 : count]) != tail:
            return 0
        return count
    except Exception:
        return 0


def _mark_session_consolidated(session_id: str, messages: list[dict[str, Any]]) -> None:
    with _state_lock:
        state = _load_state()
        sessions = state.get("sessions")
        if not isinstance(sessions, dict):
            sessions = {}
        entry = sessions.get(session_id)
        if not isinstance(entry, dict):
            entry = {}
        # Merge into the existing entry: fields owned by other
        # bookkeeping (the idle-gap clock) must survive a watermark.
        entry.update(
            {
                "count": len(messages),
                "tail": _tail_fingerprint(messages),
                "at": time.time(),
            }
        )
        sessions[session_id] = entry
        state["sessions"] = sessions
        _write_state(state)


_MAX_PENDING_TEXTS = 20


def _record_pending_notice(saved_texts: list[str]) -> None:
    """Accumulate auto-saved notes until they are shown to the user.

    Keeps the count (for state files written before texts were kept)
    and the note texts themselves, so the notice can show what was
    saved, not just how many.
    """
    with _state_lock:
        state = _load_state()
        try:
            pending = int(state.get("pending_saved") or 0)
        except Exception:
            pending = 0
        state["pending_saved"] = pending + len(saved_texts)
        texts = state.get("pending_texts")
        if not isinstance(texts, list):
            texts = []
        texts.extend(str(t) for t in saved_texts)
        state["pending_texts"] = texts[-_MAX_PENDING_TEXTS:]
        _write_state(state)


def record_pending_expiry_notice(expired_texts: list[str]) -> None:
    """Accumulate expired notes until they are shown to the user.

    Expiry must not be silent (see the forgetting design), so the
    notes an expiry pass retired are kept next to the pending save
    notices and drained by the same local-turn notice printing. The
    texts are capped like the save notices, but the total count is
    kept separately: a pass that retires more records than the cap
    must still account for every one of them in the notice (the
    printer adds a one-line summary for the rest), instead of the
    overflow records vanishing without a word.
    """
    texts = [str(t) for t in expired_texts if str(t or "").strip()]
    if not texts:
        return
    with _state_lock:
        state = _load_state()
        pending = state.get("pending_expired_texts")
        if not isinstance(pending, list):
            pending = []
        try:
            total = int(state.get("pending_expired_count") or 0)
        except Exception:
            total = 0
        if total < len(pending):
            # A state file written before the count was kept: the
            # texts it holds are all that was ever recorded.
            total = len(pending)
        state["pending_expired_count"] = total + len(texts)
        pending.extend(texts)
        state["pending_expired_texts"] = pending[-_MAX_PENDING_TEXTS:]
        _write_state(state)


def pop_pending_expiry_notices() -> tuple[list[str], int]:
    """Return and clear the expired note texts and their total count.

    The count covers every record expired since the last drain,
    including the ones whose texts fell past the display cap.
    """
    with _state_lock:
        state = _load_state()
        texts = state.get("pending_expired_texts")
        if not isinstance(texts, list) or not texts:
            return [], 0
        try:
            total = int(state.get("pending_expired_count") or 0)
        except Exception:
            total = 0
        if total < len(texts):
            total = len(texts)
        state["pending_expired_texts"] = []
        state["pending_expired_count"] = 0
        _write_state(state)
        return [str(t) for t in texts], total


def pop_pending_expiry_texts() -> list[str]:
    """Return and clear the expired note texts not yet shown."""
    texts, _total = pop_pending_expiry_notices()
    return texts


def record_pending_dedup_notice(merged_pairs: list[tuple[str, str]]) -> None:
    """Accumulate merged note pairs until they are shown to the user.

    A dedup merge must not be silent either (see the forgetting
    design): the user can only restore a merge they know happened.
    Each pair is kept as (loser text, survivor text) so the notice
    can say which note was folded into which, one line per merge.
    The texts are capped like the expiry notices, with the total
    count kept separately so merges past the cap are still
    accounted for by a summary line.
    """
    pairs = [
        (str(loser), str(survivor))
        for loser, survivor in merged_pairs
        if str(loser or "").strip() and str(survivor or "").strip()
    ]
    if not pairs:
        return
    with _state_lock:
        state = _load_state()
        pending = state.get("pending_merged_pairs")
        if not isinstance(pending, list):
            pending = []
        try:
            total = int(state.get("pending_merged_count") or 0)
        except Exception:
            total = 0
        if total < len(pending):
            total = len(pending)
        state["pending_merged_count"] = total + len(pairs)
        pending.extend([list(pair) for pair in pairs])
        state["pending_merged_pairs"] = pending[-_MAX_PENDING_TEXTS:]
        _write_state(state)


def pop_pending_dedup_notices() -> tuple[list[tuple[str, str]], int]:
    """Return and clear the merged note pairs and their total count.

    The count covers every merge since the last drain, including
    the ones whose texts fell past the display cap.
    """
    with _state_lock:
        state = _load_state()
        pending = state.get("pending_merged_pairs")
        if not isinstance(pending, list) or not pending:
            return [], 0
        try:
            total = int(state.get("pending_merged_count") or 0)
        except Exception:
            total = 0
        if total < len(pending):
            total = len(pending)
        state["pending_merged_pairs"] = []
        state["pending_merged_count"] = 0
        _write_state(state)
        pairs: list[tuple[str, str]] = []
        for entry in pending:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                pairs.append((str(entry[0]), str(entry[1])))
        return pairs, total


def pop_pending_consolidation_texts() -> list[str]:
    """Return and clear the auto-saved note texts not yet shown.

    When texts are returned, the pending count is cleared with them:
    both describe the same saves. When no texts were kept (a state
    file written by an older version), the count is left for
    :func:`pop_pending_consolidation_count`.
    """
    with _state_lock:
        state = _load_state()
        texts = state.get("pending_texts")
        if not isinstance(texts, list) or not texts:
            return []
        state["pending_texts"] = []
        state["pending_saved"] = 0
        _write_state(state)
        return [str(t) for t in texts]


def pop_pending_consolidation_count() -> int:
    """Return and clear the number of auto-saved notes not yet shown."""
    with _state_lock:
        state = _load_state()
        try:
            count = int(state.get("pending_saved") or 0)
        except Exception:
            count = 0
        if count:
            state["pending_saved"] = 0
            _write_state(state)
        return count
