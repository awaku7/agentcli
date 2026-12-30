from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Optional

from .delivery import discard_held_timers, timer_line
from .models import (
    SCHEDULE_TYPE_ONCE,
    SCHEDULE_TYPE_PERIODIC,
    ScheduleItem,
    advance_periodic_at,
    format_iso_datetime,
    parse_iso_datetime,
    utc_now,
)
from .os_failures import take_failed_timer_lines
from .store import SchedulerStore
from .run_store import SchedulerRunStore
from .identity import scheduler_instance_id

_RUNTIME_LOCK = threading.RLock()
_RUNTIME: Optional["SchedulerService"] = None
_DISPATCH_EVENT_ID = "_uag_scheduler_event_id"
_DISPATCH_EVENT_OWNER = "_uag_scheduler_event_owner"
_DISPATCH_LEASE_SECONDS = 300.0
_HISTORY_PRUNE_INTERVAL_SEC = 3600.0
_OS_FAILURE_CHECK_SEC = 5.0
_DEFAULT_SCHEDULER_RETENTION_DAYS = 30


def _scheduler_retention_days() -> int:
    """Days terminal scheduler history is kept; 0 = keep forever.

    ``UAGENT_SCHEDULER_RETENTION_DAYS``, default 30 (the same shape as
    the A2A task store retention). A value that is not a non-negative
    integer falls back to the default rather than silently disabling
    cleanup or failing startup.
    """
    from ..env_utils import env_get

    raw = (env_get("UAGENT_SCHEDULER_RETENTION_DAYS", "") or "").strip()
    if not raw:
        return _DEFAULT_SCHEDULER_RETENTION_DAYS
    try:
        days = int(raw)
    except ValueError:
        return _DEFAULT_SCHEDULER_RETENTION_DAYS
    return days if days >= 0 else _DEFAULT_SCHEDULER_RETENTION_DAYS


class SchedulerService:
    def __init__(
        self,
        event_sink: Any,
        *,
        store: SchedulerStore | None = None,
        run_store: SchedulerRunStore | None = None,
        poll_interval_s: float = 0.5,
        instance_id: str | None = None,
    ) -> None:
        self._sink = event_sink
        self._instance_id = str(instance_id or scheduler_instance_id()).strip()
        self._store = store or SchedulerStore()
        self._run_store = run_store or SchedulerRunStore()
        self._poll_interval_s = max(0.1, float(poll_interval_s or 0.5))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sink_get_original = None
        self._sink_get_wrapper = None
        self._ack_on_dequeue = False
        self._queued_event_ids: set[int] = set()
        self._queued_event_lock = threading.Lock()
        self._last_history_prune_at: float | None = None
        self._last_os_failure_check_at: float | None = None
        self._install_sink_ack_hook()

    def _install_sink_ack_hook(self) -> None:
        getter = getattr(self._sink, "get", None)
        if not callable(getter):
            return

        def _get_with_scheduler_ack(*args, **kwargs):
            event = getter(*args, **kwargs)
            self._ack_dequeued_event(event)
            return event

        try:
            setattr(self._sink, "get", _get_with_scheduler_ack)
        except Exception:
            return
        self._sink_get_original = getter
        self._sink_get_wrapper = _get_with_scheduler_ack
        self._ack_on_dequeue = True

    def _restore_sink_ack_hook(self) -> None:
        wrapper = self._sink_get_wrapper
        original = self._sink_get_original
        if wrapper is None or original is None:
            return
        try:
            if getattr(self._sink, "get", None) is wrapper:
                setattr(self._sink, "get", original)
        except Exception:
            pass
        self._sink_get_original = None
        self._sink_get_wrapper = None
        self._ack_on_dequeue = False

    def _ack_dequeued_event(self, event: Any) -> None:
        if not isinstance(event, dict):
            return
        event_id = event.pop(_DISPATCH_EVENT_ID, None)
        owner = str(event.pop(_DISPATCH_EVENT_OWNER, "") or "").strip()
        if event_id is None or not owner:
            return
        with self._queued_event_lock:
            try:
                self._store.mark_event_delivered(int(event_id), owner)
            except Exception:
                pass
            self._queued_event_ids.discard(int(event_id))

    def is_running(self) -> bool:
        return bool(
            self._thread and self._thread.is_alive() and not self._stop.is_set()
        )

    def start(self) -> None:
        if self.is_running():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None
        self._restore_sink_ack_hook()

    def snapshot(self) -> list[ScheduleItem]:
        return self._store.list_items()

    def add_item(self, item: ScheduleItem) -> ScheduleItem:
        return self._store.add_item(item)

    def delete_item(self, schedule_id: str) -> bool:
        return self._store.delete_item(schedule_id)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._fire_due_items()
            except Exception:
                pass
            try:
                self._show_failed_os_timers()
            except Exception:
                pass
            self._stop.wait(self._poll_interval_s)

    def _show_failed_os_timers(self) -> None:
        now = time.monotonic()
        checked_at = self._last_os_failure_check_at
        if checked_at is not None and now - checked_at < _OS_FAILURE_CHECK_SEC:
            return
        self._last_os_failure_check_at = now
        for line in take_failed_timer_lines():
            self._sink.put({"kind": "schedule_notice", "text": line})

    def _dispatch_pending_events(self) -> None:
        # A live queue may hold events beyond the normal claim lease. Renew
        # those claims before looking for events eligible for dispatch again.
        with self._queued_event_lock:
            for event_id in tuple(self._queued_event_ids):
                if not self._store.renew_event_lease(
                    event_id,
                    self._instance_id,
                    utc_now(),
                    lease_seconds=_DISPATCH_LEASE_SECONDS,
                ):
                    self._queued_event_ids.discard(event_id)

        # Claim and deliver one event at a time so a failure on an earlier
        # notice cannot let a later execution event overtake it.
        for _ in range(100):
            claimed = self._store.claim_pending_events(
                self._instance_id,
                utc_now(),
                lease_seconds=_DISPATCH_LEASE_SECONDS,
                limit=1,
            )
            if not claimed:
                return
            event_id, payload = claimed[0]
            delivery = dict(payload)
            if self._ack_on_dequeue:
                delivery[_DISPATCH_EVENT_ID] = event_id
                delivery[_DISPATCH_EVENT_OWNER] = self._instance_id
            try:
                if self._ack_on_dequeue:
                    with self._queued_event_lock:
                        self._queued_event_ids.add(event_id)
                        self._sink.put(delivery)
                else:
                    self._sink.put(delivery)
            except Exception as exc:
                with self._queued_event_lock:
                    self._queued_event_ids.discard(event_id)
                try:
                    self._store.release_event(
                        event_id,
                        self._instance_id,
                        error=str(exc),
                        retry_delay=self._poll_interval_s,
                    )
                except Exception:
                    pass
                return

            if self._ack_on_dequeue:
                # The event remains leased until queue.get() acknowledges it.
                # A process crash before dequeue therefore leaves durable state
                # that can be explicitly reclaimed and re-dispatched.
                continue

            # Generic sinks that expose put() but not get() cannot provide a
            # dequeue acknowledgement. Preserve compatibility by treating
            # successful sink acceptance as the delivery boundary.
            try:
                if not self._store.mark_event_delivered(event_id, self._instance_id):
                    return
            except Exception:
                return

    def _prune_history(self, now: datetime) -> None:
        """Prune terminal outbox/run history, at most once an hour.

        Only history rows are removed (see the stores' prune methods).
        Schedules and pending events are never pruned: whether a dead
        instance's timers are reclaimed by a later process or collected
        is the reclaim-at-attach design's decision, not this sweep's.
        """
        tick = time.monotonic()
        last = self._last_history_prune_at
        if last is not None and tick - last < _HISTORY_PRUNE_INTERVAL_SEC:
            return
        self._last_history_prune_at = tick
        days = _scheduler_retention_days()
        if days <= 0:
            return
        try:
            self._store.prune_terminal_events(days, now)
        except Exception:
            pass
        try:
            self._run_store.prune_terminal_runs(days, now)
        except Exception:
            pass

    def _fire_due_items(self) -> None:
        # Retry previously persisted events before creating new work. This
        # recovers transient sink failures and scheduler-thread restarts within
        # the same process owner.
        self._dispatch_pending_events()

        now = utc_now()
        self._store.reclaim_expired_claims(now)
        self._prune_history(now)
        due = self._store.claim_due_items(self._instance_id, now)
        for item, due_at in due:
            next_at: str | None = None
            if item.type == SCHEDULE_TYPE_PERIODIC and item.interval_sec > 0:
                next_at = format_iso_datetime(
                    advance_periodic_at(item.at, item.interval_sec, now=now)
                )
            try:
                event_owner = item.owner_instance_id or self._instance_id
                run = self._run_store.create(
                    item.id,
                    idempotency_key=f"{item.id}:{due_at}",
                    metadata={
                        "schedule_type": item.type,
                        "message": item.message,
                        "llm_prompt": item.llm_prompt,
                        "retry_limit": item.retry_limit,
                        "retry_backoff_sec": item.retry_backoff_sec,
                        "timeout_sec": item.timeout_sec,
                        "required_tools": list(item.required_tools),
                        "execution_mode": item.execution_mode,
                        "target_tool": item.target_tool,
                        "target_args": dict(item.target_args),
                        "owner_instance_id": event_owner,
                        "session_id": item.session_id,
                    },
                )

                base = {
                    "schedule_id": item.id,
                    "schedule_type": item.type,
                    "schedule_at": due_at,
                    "schedule_created_at": item.created_at,
                    "run_id": run.run_id,
                    "owner_instance_id": event_owner,
                    "session_id": item.session_id,
                }
                events: list[dict[str, Any]] = []
                notice = (item.message or "").strip()
                prompt = item.effective_prompt
                if notice:
                    events.append({"kind": "schedule_notice", "text": notice, **base})
                if item.execution_mode == "direct":
                    events.append({"kind": "scheduled_direct", **base})
                elif prompt:
                    events.append({"kind": "timer", "text": prompt, **base})

                finalized = self._store.finalize_claim_with_events(
                    item.id,
                    self._instance_id,
                    next_at,
                    events,
                )
                if not finalized:
                    raise RuntimeError("scheduler claim was lost before finalization")
            except Exception:
                self._store.release_claim(item.id, self._instance_id, restore_at=due_at)
                continue

        # New outbox rows are dispatched only after their schedule transition
        # committed successfully.
        self._dispatch_pending_events()


def pending_owned_timers(store: SchedulerStore, instance_id: str) -> list[ScheduleItem]:
    """Enabled one-shot items owned by *instance_id* that have not fired.

    A fired one-shot item is deleted from the store, so an owned item
    still present when the owning process exits will never fire: due
    claims only match the owning instance (or unowned items), and the
    instance id is per-process. Items owned by other processes share
    the same on-disk store and must never be counted here; unowned
    items (e.g. subscription change events) are claimable by any
    instance and are not this process's timers either.
    """
    owner = str(instance_id or "").strip()
    if not owner:
        return []
    return [
        item
        for item in store.list_items()
        if item.enabled
        and item.type == SCHEDULE_TYPE_ONCE
        and item.owner_instance_id == owner
    ]


def _notice_one_line(text: str) -> str:
    return " ".join(str(text).split())[:80]


def pending_timer_notice_lines(
    store: SchedulerStore,
    instance_id: str,
    *,
    held: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Notice lines for this process's timers left pending at exit.

    The store is shared on disk with any UAG process using the same
    state directory, and printed lines are broadcast to the current
    room in a Web process, so the notice is fenced to the local
    identity (the same rule as the memory save notices) and counts
    only items owned by this instance. The list is empty when no
    timer is pending. Callers whose stdout is not user-visible at
    shutdown (the GUI redirects it to a log buffer that is painted
    by a timer the closing window never runs again) surface these
    lines through their own UI instead of relying on print().
    ``held`` are timers that fired but still wait for their conversation.
    """
    held = held or []
    try:
        items = pending_owned_timers(store, instance_id)
    except Exception:
        items = []
    if not items and not held:
        return []
    try:
        from ..runtime.identity_context import current_turn_is_local

        if not current_turn_is_local():
            return []
    except Exception:
        pass
    from ..i18n import _

    lines = [
        _("[timer] %(count)d pending timer(s) will not fire after exit")
        % {"count": len(items) + len(held)}
    ]
    lines.extend(timer_line(event) for event in held)
    for item in items:
        try:
            when = (
                parse_iso_datetime(item.at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            )
        except Exception:
            when = item.at
        label = _notice_one_line(item.message or item.effective_prompt)
        lines.append(_("[timer] - %(at)s: %(label)s") % {"at": when, "label": label})
    return lines


def print_pending_timer_notice(store: SchedulerStore, instance_id: str) -> list[str]:
    """Print the pending-timer notice and return the printed lines."""
    lines = pending_timer_notice_lines(store, instance_id, held=discard_held_timers())
    for line in lines:
        print(line)
    return lines


def _log_reclaim_skip(reason: str, error: Exception) -> None:
    """Record why the startup pass left something untouched."""
    try:
        from ..runtime.logging_setup import log_event

        log_event(
            "scheduler.reclaim_skipped",
            reason=reason,
            error_type=type(error).__name__,
        )
    except Exception:
        pass


def prune_scheduler_owner_records(store: SchedulerStore | None = None) -> int:
    """Drop owner records nobody needs; return how many were dropped.

    Every process leaves its owner record behind on exit, so without
    this each run would add a file forever. A record is needed only
    while its process may run, or while the store still holds timers or
    pending events of that owner. Owners that used another schedules
    file are left to a process using that file: their timers cannot be
    seen from here. Best-effort.
    """
    from ..runtime import process_registry

    try:
        recorded = process_registry.list_scheduler_owner_record_ids()
        if not recorded:
            return 0
        store = store or SchedulerStore()
        schedules_key = process_registry.schedules_key(store.path)
        owners = set(store.list_owner_instance_ids())
    except Exception as exc:
        _log_reclaim_skip("prune", exc)
        return 0
    pruned = 0
    for recorded_id in recorded:
        if recorded_id in owners:
            continue
        try:
            record = process_registry.find_scheduler_owner_record(recorded_id)
            if record is None or record.get("schedules_key") != schedules_key:
                continue
            if process_registry.scheduler_owner_confirmed_dead(recorded_id) is True:
                process_registry.forget_scheduler_owner_record(recorded_id)
                pruned += 1
        except Exception:
            # A damaged record of an owner without timers is left alone;
            # it affects nobody else.
            continue
    return pruned


def reclaim_orphaned_timers(
    store: SchedulerStore,
    instance_id: str,
    *,
    now: datetime | None = None,
) -> list[ScheduleItem]:
    """Reclaim dead owners' timers at scheduler startup; delete the rest.

    Returns the items reclaimed for this instance (for the startup
    notice). The pass is fenced to the local identity: the store is
    shared on disk with any UAG process using the same state
    directory, and printed lines in a Web process are broadcast to the
    current room, so a non-local turn must neither move nor delete
    another owner's timers. The exit notice only displays and fails
    open; this pass also deletes, so it fails closed instead.

    An owner is reclaimed only when the process registry confirms it
    is dead: its owner record is marked as exited, or names a process
    run that no longer exists. When the evidence cannot be read, or the
    process cannot be examined, the owner is left untouched. An expired
    one-shot of a dead owner is discarded, not reclaimed, so it never
    fires late. Owners with no record cannot be confirmed dead; the
    user accepted deleting their schedules and pending events
    immediately rather than keeping them for a later reclaim -- but not
    while a UAG process without an owner record (an older version) may
    be running, since the timers could be its own. Live owners are
    never touched. Within the pass, reclaim runs before deletion, and
    owner records no longer needed are pruned last.
    """
    owner = str(instance_id or "").strip()
    if not owner:
        return []
    try:
        from ..runtime.identity_context import current_turn_is_local

        if not current_turn_is_local():
            return []
    except Exception:
        return []
    from ..runtime import process_registry

    try:
        others = [
            other
            for other in store.list_owner_instance_ids()
            if other and other != owner
        ]
    except Exception:
        return []
    dead: list[str] = []
    unrecorded: list[str] = []
    for other in others:
        try:
            confirmed_dead = process_registry.scheduler_owner_confirmed_dead(other)
        except Exception as exc:
            # Evidence that cannot even be read confirms nothing; leave
            # the owner untouched rather than deleting on a guess.
            _log_reclaim_skip("evidence_unreadable", exc)
            confirmed_dead = False
        if confirmed_dead is None:
            unrecorded.append(other)
        elif confirmed_dead:
            dead.append(other)

    now_dt = now or utc_now()
    reclaimed: list[ScheduleItem] = []
    for other in dead:
        try:
            store.discard_expired_once_items(other, now_dt)
            snapshot = [
                item
                for item in store.list_items()
                if item.enabled and item.owner_instance_id == other
            ]
            result = store.reclaim_orphaned_instance(other, owner)
        except Exception:
            continue
        moved = int(result.get("schedules", 0) or 0)
        if moved > 0:
            reclaimed.extend(snapshot[:moved])
    for other in unrecorded:
        try:
            store.delete_orphaned_instance(other)
        except Exception:
            continue
    prune_scheduler_owner_records(store)
    return reclaimed


def reclaimed_timer_notice_lines(items: list[ScheduleItem]) -> list[str]:
    """Startup notice lines for timers reclaimed from a dead owner.

    Same shape as the exit notice: a count line, then one line per
    timer with its due time and label, so the user can see what the
    new process took over instead of the timers moving silently.
    """
    if not items:
        return []
    from ..i18n import _

    lines = [
        _("[timer] %(count)d timer(s) reclaimed from the previous session")
        % {"count": len(items)}
    ]
    for item in items:
        try:
            when = (
                parse_iso_datetime(item.at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            )
        except Exception:
            when = item.at
        label = _notice_one_line(item.message or item.effective_prompt)
        lines.append(_("[timer] - %(at)s: %(label)s") % {"at": when, "label": label})
    return lines


def print_reclaimed_timer_notice(store: SchedulerStore, instance_id: str) -> list[str]:
    """Run the startup reclaim pass, print its notice, return the lines."""
    lines = reclaimed_timer_notice_lines(reclaim_orphaned_timers(store, instance_id))
    for line in lines:
        print(line)
    return lines


def start_background_scheduler(
    event_sink: Any,
    *,
    store: SchedulerStore | None = None,
    poll_interval_s: float = 0.5,
) -> SchedulerService:
    global _RUNTIME
    with _RUNTIME_LOCK:
        if _RUNTIME is not None and _RUNTIME.is_running():
            return _RUNTIME
        _RUNTIME = SchedulerService(
            event_sink,
            store=store,
            poll_interval_s=poll_interval_s,
        )
        # Startup reclaim, before the poll loop starts: timers whose
        # owner process is confirmed dead move to this process, and
        # owners that cannot be confirmed are dropped (see
        # reclaim_orphaned_timers). Only the CLI and GUI start the
        # background scheduler, and both are local entry points.
        # Best-effort: a failure here must never keep the scheduler
        # from starting.
        try:
            print_reclaimed_timer_notice(_RUNTIME._store, _RUNTIME._instance_id)
        except Exception:
            pass
        _RUNTIME.start()
        return _RUNTIME


def stop_background_scheduler() -> list[str]:
    global _RUNTIME
    with _RUNTIME_LOCK:
        runtime = _RUNTIME
        _RUNTIME = None
    if runtime is not None:
        try:
            runtime.stop()
        except Exception:
            pass
        # The scheduler is stopped, so any of this process's one-shot
        # timers still in the store can never fire. Tell the user
        # instead of letting them die silently. The printed lines are
        # also returned so a caller whose stdout is not visible at
        # shutdown (the GUI) can surface them through its own UI.
        return print_pending_timer_notice(runtime._store, runtime._instance_id)
    return []


def is_background_scheduler_running() -> bool:
    with _RUNTIME_LOCK:
        return bool(_RUNTIME is not None and _RUNTIME.is_running())
