"""The GUI's captured output, with the kind of each stretch of text. Free of Qt."""

from __future__ import annotations

import io


class LogBuffer(io.StringIO):
    """A text buffer that remembers which kind of output was written where.

    Callers hold ``state._log_lock``. Writing always appends, whatever was read last.
    """

    def __init__(self) -> None:
        super().__init__()
        self._marks: list[tuple[int, str]] = []

    def write(self, data: str) -> int:
        return self.write_kind(data, "output")

    def write_kind(self, data: str, kind: str) -> int:
        self.seek(0, io.SEEK_END)
        # Each user message is written at once and starts a new stretch.
        if kind == "user" or not self._marks or self._marks[-1][1] != kind:
            self._marks.append((self.tell(), kind))
        return super().write(data)


def read_segments(buffer: io.StringIO, start: int) -> tuple[list[tuple[str, str]], int]:
    """Return the ``(kind, text)`` stretches written since ``start``, and the end."""
    buffer.seek(start)
    data = buffer.read()
    end = buffer.tell()
    if not data:
        return [], end
    marks: list[tuple[int, str]] = getattr(buffer, "_marks", [])
    before = [mark for mark in marks if mark[0] <= start]
    kind = before[-1][1] if before else "output"
    segments: list[tuple[str, str]] = []
    position = start
    for mark_start, mark_kind in marks[len(before) :]:
        if mark_start > position:
            segments.append((kind, data[position - start : mark_start - start]))
        position, kind = mark_start, mark_kind
    if position < end:
        segments.append((kind, data[position - start :]))
    if before:
        del marks[: len(before) - 1]
    return segments, end
