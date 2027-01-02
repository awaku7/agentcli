"""Printing of pending memory-save notices.

Kept separate from core_impl.logs so the session-store logging
callback can use it too: under the default sqlite session backend
that callback replaces the plain log path, and importing
core_impl.logs from there would cycle (it imports the core module).
"""

from __future__ import annotations

from typing import Any

from ..i18n import _


def _one_line(note: str) -> str:
    return " ".join(str(note).split())[:80]


def print_memory_notices(store: Any = None) -> None:
    """Print the pending memory-save notices from every save path.

    The tool and consolidation notices do not depend on a session
    store being attached; the marker notices live on the store.
    """
    if store is not None:
        try:
            for notice in store.drain_memory_notices():
                print(notice)
        except Exception:
            pass
    try:
        from ..tools.long_memory import pop_pending_tool_save_notices

        for note in pop_pending_tool_save_notices():
            print(_("[memory] saved: %(note)s") % {"note": _one_line(note)})
    except Exception:
        pass
    try:
        from .identity_context import current_turn_is_local

        if not current_turn_is_local():
            # Consolidation only ever runs for the local identity,
            # and its pending state is a file shared with any process
            # using the same memory directory. A remote (Web) turn
            # must not drain it: printed lines are broadcast to the
            # current room there. Leave the notices pending for a
            # local turn.
            return
        from .memory_consolidation import (
            pop_pending_consolidation_count,
            pop_pending_consolidation_texts,
            pop_pending_dedup_notices,
            pop_pending_expiry_notices,
        )

        texts = pop_pending_consolidation_texts()
        if texts:
            for note in texts:
                print(_("[memory] auto-saved: %(note)s") % {"note": _one_line(note)})
        else:
            auto_saved = pop_pending_consolidation_count()
            if auto_saved:
                print(
                    _("[memory] auto-saved %(count)d note(s) from past conversations")
                    % {"count": auto_saved}
                )
        # Expiry is shown the same way, one line per record: retiring
        # a memory must never be silent (see the forgetting design).
        # When more records expired than the kept texts, a summary
        # line accounts for the rest instead of dropping them quietly.
        expiry_texts, expiry_total = pop_pending_expiry_notices()
        for note in expiry_texts:
            print(_("[memory] expired: %(note)s") % {"note": _one_line(note)})
        if expiry_total > len(expiry_texts):
            print(
                _("[memory] expired: %(count)d more note(s) (see :mem-restore)")
                % {"count": expiry_total - len(expiry_texts)}
            )
        # Dedup merges are shown the same way, one line per merge,
        # naming the note that was folded in and the one that stays:
        # a merge the user never hears about is a merge they can
        # never restore.
        merged_pairs, merged_total = pop_pending_dedup_notices()
        for loser, survivor in merged_pairs:
            print(
                _("[memory] merged: %(loser)s -> %(survivor)s")
                % {"loser": _one_line(loser), "survivor": _one_line(survivor)}
            )
        if merged_total > len(merged_pairs):
            print(
                _("[memory] merged: %(count)d more note(s) (see :mem-restore)")
                % {"count": merged_total - len(merged_pairs)}
            )
    except Exception:
        pass
