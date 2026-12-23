"""Choose proportional or fixed-width type for output text. Free of Qt for testing."""

from __future__ import annotations

import re

# Log lines start with a tag such as "[INFO]"; Markdown links also start with "[".
_FIXED_LINE = re.compile(r"\s*(?:\[[A-Za-z_ ]+\](?!\()|\||```|---)|(?: {4}|\t)")


class LineStyler:
    """Split appended text into ``(segment, fixed_width)`` parts.

    Logs, tables and code keep fixed-width type so that columns line up;
    everything else is prose. Streamed text arrives in pieces, so the choice made
    at the start of a line holds until the line ends.
    """

    def __init__(self) -> None:
        self._line = ""
        self._fixed = False
        self._in_code = False

    def feed(self, text: str) -> list[tuple[str, bool]]:
        parts: list[tuple[str, bool]] = []
        for piece in text.splitlines(keepends=True):
            if not self._line:
                self._fixed = self._in_code or bool(_FIXED_LINE.match(piece))
            self._line += piece
            if parts and parts[-1][1] == self._fixed:
                parts[-1] = (parts[-1][0] + piece, self._fixed)
            else:
                parts.append((piece, self._fixed))
            if piece.endswith(("\n", "\r")):
                if self._line.lstrip().startswith("```"):
                    self._in_code = not self._in_code
                self._line = ""
        return parts
