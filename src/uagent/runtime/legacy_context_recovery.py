"""User-visible compatibility helpers for legacy context recovery paths."""

from __future__ import annotations

from typing import Any

from ..i18n import _
from .context_recovery import ContextRecoveryManager


def rollback_largest_recent_history(
    messages: list[dict[str, Any]],
    *,
    lookback: int = 10,
    preserve_latest_user: bool = False,
) -> dict[str, int] | None:
    """Apply the bounded legacy rollback with the shared translated notice."""

    selected = ContextRecoveryManager.select_bounded_rollback(
        messages, lookback=lookback
    )
    if selected is None:
        return None
    selected_index = selected[0]
    latest_user_index = next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if isinstance(messages[index], dict)
            and messages[index].get("role") == "user"
        ),
        None,
    )
    if preserve_latest_user and latest_user_index is None:
        return None
    preserved_user = (
        messages[latest_user_index]
        if preserve_latest_user
        and latest_user_index is not None
        and latest_user_index >= selected_index
        else None
    )

    def _notice(lookback_count: int, removed: int, size: int) -> dict[str, Any]:
        if preserved_user is not None:
            removed = max(0, removed - 1)
            return {
                "role": "system",
                "content": _(
                    "context.rollback_notice_preserving_latest_user",
                    default=(
                        "The context limit was exceeded. The largest message among "
                        "the last %(lookback)d messages and all following messages "
                        "except the latest user request were removed (%(removed)d "
                        "message(s), largest size %(size)d bytes). Re-plan any "
                        "removed tool operation; do not assume it completed."
                    ),
                    lookback=lookback_count,
                    removed=removed,
                    size=size,
                ),
                "_uagent_internal": True,
            }
        return {
            "role": "system",
            "content": _(
                "context.rollback_notice",
                default=(
                    "The context limit was exceeded. The largest message among the "
                    "last %(lookback)d messages and all following messages were removed "
                    "(%(removed)d message(s), largest size %(size)d bytes). "
                    "Re-plan any removed tool operation; do not assume it completed."
                ),
                lookback=lookback_count,
                removed=removed,
                size=size,
            ),
            "_uagent_internal": True,
        }

    result = ContextRecoveryManager.apply_legacy_bounded_rollback(
        messages,
        lookback=lookback,
        notice_builder=_notice,
    )
    if result is not None and preserved_user is not None:
        notice = messages.pop()
        messages.extend((preserved_user, notice))
        result["removed"] = max(0, result["removed"] - 1)
    return result


__all__ = ["rollback_largest_recent_history"]
