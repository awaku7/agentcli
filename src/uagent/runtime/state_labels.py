"""Localized words for the outcome of a tool call, command, or Job."""

from __future__ import annotations

from ..i18n import _


def state_label(state: str) -> str:
    """The word shown to people for a state; unknown states stay as they are."""
    labels = {
        "success": _("success"),
        "completed": _("completed"),
        "failed": _("failed"),
        "timeout": _("timed out"),
        "timed_out": _("timed out"),
        "cancelled": _("cancelled"),
        "denied": _("denied"),
        "blocked": _("blocked"),
        "policy": _("blocked by policy"),
        "invalid_args": _("invalid arguments"),
        "started": _("started"),
        "running": _("running"),
        "queued": _("queued"),
        "waiting_for_user": _("waiting for user input"),
        "killed": _("stopped"),
    }
    return labels.get(str(state), str(state))


__all__ = ["state_label"]
