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
design). Opt out with ``UAGENT_MEMORY_EXPIRY=0`` (or the master
``UAGENT_MEMORY=0``); the consolidation opt-outs stop the pass too,
since expiry only ever rides along with a consolidation pass.

Every failure is swallowed: expiry is background bookkeeping and
must never disturb a conversation turn. A failed pass simply leaves
the records for the next one.
"""

from __future__ import annotations

from typing import Any

from ..env_utils import env_get

#: Days without an actual projected use after which a record expires.
EXPIRY_DAYS = 90.0


def expiry_enabled() -> bool:
    """Whether the expiry pass is active."""
    master = (env_get("UAGENT_MEMORY") or "").strip().lower()
    if master in ("0", "false", "no", "off"):
        return False
    value = (env_get("UAGENT_MEMORY_EXPIRY") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def run_expiry_pass(*, now: float | None = None) -> list[dict[str, Any]]:
    """Expire stale records in the SQLite memory store, once.

    Returns the records that were expired (empty when the pass is
    disabled, the backend is not SQLite, or anything failed). The
    expired notes are queued for the pending memory notices through
    the consolidation notice channel, so they are shown one per line
    on the next local turn like saved notes are.
    """
    if not expiry_enabled():
        return []
    try:
        from ..tools.long_memory import is_sqlite_backend

        if not is_sqlite_backend():
            return []
        from ..tools.long_memory import _sqlite_path
        from .memory_store import open_memory_store

        store = open_memory_store(_sqlite_path())
        try:
            expired = store.expire_unused(now=now, max_age_days=EXPIRY_DAYS)
        finally:
            store.close()
    except Exception:
        return []
    if expired:
        try:
            from .memory_consolidation import record_pending_expiry_notice

            record_pending_expiry_notice(
                [str(record.get("note") or "") for record in expired]
            )
        except Exception:
            pass
    return expired


__all__ = ["EXPIRY_DAYS", "expiry_enabled", "run_expiry_pass"]
