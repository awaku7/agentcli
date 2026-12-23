"""Shared mutable state for the uagent GUI (split from scheckgui.py)."""

from __future__ import annotations

import io
import threading
from typing import Optional

from .log_buffer import LogBuffer

# In-memory log buffer (thread-safe via _log_lock)
_log_buffer: "io.StringIO" = LogBuffer()
_log_lock = threading.Lock()
# Where in the buffer a new session's output begins; the window clears the output
# pane there. Marked by the worker, so later output is never cleared with it.
_session_log_start: Optional[int] = None


def mark_new_session_output() -> None:
    """Make the output pane start over with whatever is written from now on."""
    global _session_log_start
    with _log_lock:
        _log_buffer.seek(0, io.SEEK_END)
        _session_log_start = _log_buffer.tell()


def take_session_log_start() -> Optional[int]:
    """Return and reset the mark. The caller holds ``_log_lock``."""
    global _session_log_start
    start, _session_log_start = _session_log_start, None
    return start


# One of colors.MODES
_THEME_MODE = "system"

# Font size level: 0=small, 1=medium, 2=large
_FONT_SIZE_LEVEL = 1
_UI_FONT_SIZES = {0: 9, 1: 10, 2: 12}
_MONO_FONT_SIZES = {0: 9, 1: 10, 2: 12}
_UI_FONT_SIZES_MAC = {0: 11, 1: 13, 2: 15}
_FONT_SIZE_NAMES = {0: "small", 1: "medium", 2: "large"}
# Also holds the theme.
_FONT_SIZE_CONFIG_FILE: Optional[str] = None
