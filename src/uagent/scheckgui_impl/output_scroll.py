"""Decide when the GUI output pane follows new text. Free of Qt for testing."""

from __future__ import annotations


class ScrollFollower:
    """Follow new output until the reader scrolls up, and again from the bottom.

    The decision is kept instead of being derived from the scroll position on each
    append: resizing the window or changing the font also moves the bottom away.
    """

    def __init__(self, margin: int = 24) -> None:
        self.following = True
        self._margin = margin
        self._last_value = 0

    def on_value_changed(self, value: int, maximum: int) -> None:
        if value >= maximum - self._margin:
            self.following = True
        elif value < self._last_value:
            self.following = False
        self._last_value = value
