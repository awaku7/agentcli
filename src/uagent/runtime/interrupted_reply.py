"""The mark on a reply that the user stopped before it was complete.

The history keeps the text of such a reply with a note for the model. The note
is fixed English text, so what people read shows a translated one instead.
"""

from __future__ import annotations

from typing import Any

from ..i18n import _

# The model reads this in the history, so it is not translated.
INTERRUPTED_REPLY_NOTE = "[The user interrupted this reply before it was complete.]"


def mark_interrupted_reply(text: str) -> str:
    """Return the history text of a reply that the user stopped."""
    return f"{text}\n\n{INTERRUPTED_REPLY_NOTE}"


def interrupted_reply_for_display(content: Any) -> Any:
    """Replace the note at the end of an assistant text with a translated one.

    Anything else is returned unchanged.
    """
    if not isinstance(content, str) or not content.endswith(INTERRUPTED_REPLY_NOTE):
        return content
    return f"{content.removesuffix(INTERRUPTED_REPLY_NOTE)}[{_('Stopped by user.')}]"


__all__ = [
    "INTERRUPTED_REPLY_NOTE",
    "interrupted_reply_for_display",
    "mark_interrupted_reply",
]
