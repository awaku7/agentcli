"""Expiry of unused long-term memory records (forgetting design, stage 2).

The background consolidation pass runs this alongside its extraction
work: records that were neither pinned nor used — their evidence
actually projected to the model — for 90 days are marked ``expired``.
Expiry is deliberately not a tombstone. An expired record leaves
projection, search and listings like a deleted one, but the fact may
be saved again when it comes up in conversation, and the record can
be restored with ``:mem-restore``. Only explicit forgetting
(``deleted``) and retirement (``superseded``) form the forget
boundary that background re-learning and past-session screening
respect.

The pass operates on the SQLite store only. The JSONL backend never
advances last-used timestamps on projection, so counting 90 days
there would expire records that are in daily use (see the forgetting
design). The same applies while projection itself is disabled
(``UAGENT_MEMORY_PROJECTION=0``): no use is recorded then, so the
pass does not run, and it restarts the measurement clock instead so
the unrecorded period is not counted as unused time when projection
comes back. Opt out with ``UAGENT_MEMORY_EXPIRY=0`` (or the master
``UAGENT_MEMORY=0``); the consolidation opt-outs stop the pass too,
since expiry only ever rides along with a consolidation pass.

Only legacy (unscoped) records expire, for now. A scoped record's
text belongs to its author and its audience: putting it in the
shared local notice file would show one principal's private memory
on another's local turn, and the author would never see it there —
and until scoped authors have a notice and restore surface of their
own, scoped records are not expired at all (decision of
2027-01-02; see the forgetting design). Legacy expiries are
announced through the local pending notices.

The pass also guards against long gaps in its own running: if the
previous pass ran 30 days or more ago (or never ran, counting from
when measurement started) — the app unused for months, projection
and consolidation both stopped, or a stretch on the JSONL backend
— the measurement clock restarts instead of expiring everything at
once, because that time recorded no use either way.

Every failure is swallowed: expiry is background bookkeeping and
must never disturb a conversation turn. A failed pass simply leaves
the records for the next one.
"""

from __future__ import annotations

import time
from typing import Any

from ..env_utils import env_get

#: Days without an actual projected use after which a record expires.
EXPIRY_DAYS = 90.0

_DISABLED = ("0", "false", "no", "off")


def _projection_disabled() -> bool:
    # This check must match projection itself exactly: projection treats
    # any value outside its true-list ("1", "true", "yes", "on") as
    # disabled — including an empty value from a bare
    # ``UAGENT_MEMORY_PROJECTION=`` line — so a disabled-list here
    # would leave expiry running for values like "" or "disabled"
    # while no use is being recorded. Use projection's own helper.
    from .memory_projection import _enabled as _projection_enabled

    return not _projection_enabled("UAGENT_MEMORY_PROJECTION", default=True)


def expiry_enabled() -> bool:
    """Whether the expiry pass is active."""
    master = (env_get("UAGENT_MEMORY") or "").strip().lower()
    if master in _DISABLED:
        return False
    if _projection_disabled():
        return False
    value = (env_get("UAGENT_MEMORY_EXPIRY") or "1").strip().lower()
    return value not in _DISABLED


def _is_legacy_record(record: dict[str, Any]) -> bool:
    """Whether a store row sits on the legacy (local, unscoped) shelf."""
    audience = str(record.get("audience_type") or "legacy")
    return audience == "legacy" and not str(record.get("owner_id") or "")


def run_expiry_pass(*, now: float | None = None) -> list[dict[str, Any]]:
    """Expire stale records in the SQLite memory store, once.

    Returns the records that were expired (empty when the pass is
    disabled, the backend is not SQLite, or anything failed). The
    expired legacy notes are queued for the pending memory notices
    through the consolidation notice channel, so they are shown one
    per line on the next local turn like saved notes are (scoped
    records do not expire yet; see the module docstring).
    """
    try:
        from ..tools.long_memory import is_sqlite_backend

        if not is_sqlite_backend():
            return []
        from ..tools.long_memory import _sqlite_path
        from .memory_store import open_memory_store

        if _projection_disabled():
            # No use is being recorded while projection is off, so
            # nothing may expire — and the measurement clock restarts
            # now, so the silent period is not later counted as
            # unused time (the JSONL reasoning in the docstring).
            try:
                store = open_memory_store(_sqlite_path())
                try:
                    store.reset_expiry_clock(
                        at=time.time() if now is None else float(now)
                    )
                finally:
                    store.close()
            except Exception:
                pass
            return []
        if not expiry_enabled():
            return []
        store = open_memory_store(_sqlite_path())
        try:
            expired = store.expire_unused(now=now, max_age_days=EXPIRY_DAYS)
        finally:
            store.close()
    except Exception:
        return []
    legacy_notes = [
        str(record.get("note") or "") for record in expired if _is_legacy_record(record)
    ]
    if legacy_notes:
        try:
            from .memory_consolidation import record_pending_expiry_notice

            record_pending_expiry_notice(legacy_notes)
        except Exception:
            pass
    return expired


__all__ = ["EXPIRY_DAYS", "expiry_enabled", "run_expiry_pass"]
