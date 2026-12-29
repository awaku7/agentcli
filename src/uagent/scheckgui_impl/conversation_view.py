"""Show a conversation in the GUI output pane, part by part.

Answers appear as they are written and are formatted once complete. Reasoning and
tool traces fold into one line that opens on a click.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape

from PySide6 import QtCore, QtGui, QtWidgets

from .code_color import Highlighter, load_highlighter
from .conversation_html import (
    DARK,
    LIGHT,
    Style,
    reasoning_summary,
    tool_status,
    tool_summary,
)
from . import theme

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_GAPS = {"user": 14, "answer": 10}
_FOLD_GAP = 4


def _mix(first: QtGui.QColor, second: QtGui.QColor, share: float) -> str:
    """Return ``first`` with ``share`` of ``second`` blended in."""
    return QtGui.QColor(
        *(
            round(a * (1 - share) + b * share)
            for a, b in zip(first.getRgb()[:3], second.getRgb()[:3])
        )
    ).name()


@dataclass(eq=False)
class _Block:
    block_id: int
    kind: str
    start: int
    end: int | None = None
    text: str = ""
    parts: list[tuple[str, str]] = field(default_factory=list)
    expanded: bool = False


class ConversationView:
    """Output parts and where they are in the document.

    Everything else is only ever added at the end, so positions change just when a
    fold above them opens or closes.
    """

    def __init__(
        self,
        browser: QtWidgets.QTextBrowser,
        append_log: Callable[[str], None],
        reset_log_style: Callable[[], None],
    ) -> None:
        self._browser = browser
        self._append_log = append_log
        self._reset_log_style = reset_log_style
        self._render: Callable[[str], str] | None = None
        self._render_mermaid: (
            Callable[[str, str, tuple[str, str] | None], str | None] | None
        ) = None
        self._highlight: Highlighter | None = None
        self._open: _Block | None = None
        self._folds: dict[int, _Block] = {}
        self._closed: list[_Block] = []
        self._next_id = 1

    def prepare(self) -> None:
        """Load the Markdown renderer. May install it: call off the UI thread.

        Answers stay as written until it is there, or when it cannot be installed.
        """
        from ..tools.pdf_export_html import markdown_renderer

        self._render = markdown_renderer()
        self._highlight = load_highlighter()
        from .mermaid_inline import load_renderer

        self._render_mermaid = load_renderer()

    def clear(self) -> None:
        self._open = None
        self._folds.clear()
        self._closed.clear()
        self._browser.clear()
        self._reset_log_style()

    def feed(self, kind: str, text: str) -> None:
        """Add output of one kind; anything unknown is ordinary log text."""
        part = kind
        if kind.startswith("tool_"):
            kind = "tool"
        if kind == "user":
            self.finish()
            self._insert_block("user", text)
            return
        if kind not in {"answer", "reasoning", "tool"}:
            if self._open is not None and not text.strip():
                return  # what is left of a status line amid an answer
            self.finish()
            self._append_log(text)
            return
        text = _ANSI.sub("", text)
        if self._open is not None and self._open.kind != kind:
            if not text.strip():
                return
            self.finish()
        if self._open is None:
            text = text.lstrip("\n")
            if not text.strip():
                return
            self._open = self._new_block(kind)
        block = self._open
        block.text += text
        if kind == "tool":
            block.parts.append((part, text))
            self._draw(block)
        elif kind == "reasoning":
            self._append_log(f"\x1b[90m{text}\x1b[0m")
        else:
            self._append_log(text)

    def finish(self) -> None:
        """Format the part being written, if any."""
        block, self._open = self._open, None
        if block is None:
            return
        self._draw(block)
        self._close(block)

    def add_answer(self, text: str) -> None:
        self.finish()
        self._insert_block("answer", text)

    def toggle(self, block_id: int) -> None:
        block = self._folds.get(block_id)
        if block is not None:
            block.expanded = not block.expanded
            self._draw(block)

    def recolor(self, translate: Callable[[str], str]) -> None:
        """Draw everything again after a theme change.

        ``translate`` gives the new colour of text outside the parts drawn here.
        """
        bar = self._browser.verticalScrollBar()
        position = bar.value()
        document = self._browser.document()
        changes = []
        paragraph = document.begin()
        while paragraph.isValid():
            pieces = paragraph.begin()
            while not pieces.atEnd():
                piece = pieces.fragment()
                brush = piece.charFormat().foreground()
                if brush.style() != QtCore.Qt.NoBrush:
                    color = brush.color().name()
                    if translate(color) != color:
                        changes.append(
                            (piece.position(), piece.length(), translate(color))
                        )
                pieces += 1
            paragraph = paragraph.next()
        cursor = QtGui.QTextCursor(document)
        cursor.beginEditBlock()
        for start, length, color in changes:
            cursor.setPosition(start)
            cursor.setPosition(start + length, QtGui.QTextCursor.KeepAnchor)
            changed = QtGui.QTextCharFormat()
            changed.setForeground(QtGui.QColor(color))
            cursor.mergeCharFormat(changed)
        for block in [*self._closed, self._open]:
            if block is not None and (block.end is not None or block.kind == "tool"):
                self._draw(block)
        cursor.endEditBlock()
        bar.setValue(position)

    # -- drawing --------------------------------------------------------

    def _document_end(self) -> QtGui.QTextCursor:
        cursor = QtGui.QTextCursor(self._browser.document())
        cursor.movePosition(QtGui.QTextCursor.End)
        return cursor

    def _new_paragraph(self) -> None:
        self._document_end().insertBlock(
            QtGui.QTextBlockFormat(), QtGui.QTextCharFormat()
        )

    def _new_block(self, kind: str) -> _Block:
        if not self._document_end().atBlockStart():
            self._new_paragraph()
        self._reset_log_style()
        block = _Block(self._next_id, kind, self._document_end().position())
        self._next_id += 1
        if kind in {"tool", "reasoning"}:
            self._folds[block.block_id] = block
        return block

    def _insert_block(self, kind: str, text: str) -> None:
        block = self._new_block(kind)
        block.text = text
        self._draw(block)
        self._close(block)

    def _close(self, block: _Block) -> None:
        # The paragraph in between keeps the next part out of this one's range.
        block.end = self._document_end().position()
        self._closed.append(block)
        self._new_paragraph()
        self._reset_log_style()

    def _html(self, block: _Block) -> str | None:
        style = self._style()
        if block.kind == "user":
            return style.user(block.text)
        if block.kind == "answer":
            if self._render is None:
                return None
            return style.answer(
                block.text,
                self._render,
                self._highlight,
                self._render_mermaid,
            )
        if block.kind == "tool":
            calls = "".join(text for kind, text in block.parts if kind == "tool")
            summary = tool_summary(calls or block.text)
            status = tool_status([kind for kind, _text in block.parts])
            body = style.trace(block.parts)
        else:
            summary, status = reasoning_summary(block.text), None
            body = escape(block.text.strip("\n"))
        return style.fold(
            block.block_id, summary, body if block.expanded else None, status
        )

    def _draw(self, block: _Block) -> None:
        html = self._html(block)
        cursor = QtGui.QTextCursor(self._browser.document())
        old_end = self._document_end().position() if block.end is None else block.end
        cursor.setPosition(block.start)
        cursor.setPosition(old_end, QtGui.QTextCursor.KeepAnchor)
        if html is None:
            if cursor.hasSelection():
                return
            self._append_log(block.text)
            return
        cursor.beginEditBlock()
        cursor.removeSelectedText()
        cursor.setBlockFormat(QtGui.QTextBlockFormat())
        cursor.insertHtml(html)
        self._add_gap(block)
        cursor.endEditBlock()
        if block.end is not None:
            block.end = cursor.position()
            moved = block.end - old_end
            for other in self._closed[self._closed.index(block) + 1 :]:
                other.start += moved
                other.end = (other.end or other.start) + moved
            if self._open is not None:
                self._open.start += moved

    def _add_gap(self, block: _Block) -> None:
        """Leave some room above a part."""
        gap = _GAPS.get(block.kind, _FOLD_GAP)
        first = QtGui.QTextCursor(self._browser.document())
        first.setPosition(block.start)
        table = first.currentTable()
        if table is None:
            first.movePosition(QtGui.QTextCursor.NextCharacter)
            table = first.currentTable()
        if table is not None:
            table_format = table.format()
            table_format.setTopMargin(gap)
            table_format.setBottomMargin(_FOLD_GAP)
            table.setFormat(table_format)
            return
        first.setPosition(block.start)
        paragraph = first.blockFormat()
        paragraph.setTopMargin(gap)
        first.setBlockFormat(paragraph)

    def _style(self) -> Style:
        palette = self._browser.palette()
        base = palette.color(QtGui.QPalette.Base)
        text = palette.color(QtGui.QPalette.Text)
        accent = QtGui.QColor("#2f6f73")
        dark = base.lightness() < text.lightness()
        high_contrast = theme._is_high_contrast()
        if dark:
            accent = QtGui.QColor("#7fb9bd")
        fixed = [*self._browser.font().families(), "monospace"]
        return Style(
            text_fonts=", ".join(f"'{name}'" for name in theme.text_families()),
            fixed_fonts=", ".join(f"'{name}'" for name in fixed),
            text=text.name(),
            muted=_mix(text, base, 0.4),
            panel=_mix(base, text, 0.06),
            border=_mix(base, text, 0.25),
            accent=accent.name(),
            message=_mix(base, accent, 0.16),
            colors=DARK if dark else LIGHT,
            mermaid_theme=(
                "high-contrast" if high_contrast else "dark" if dark else "default"
            ),
            mermaid_contrast_colors=(
                (base.name(), text.name()) if high_contrast else None
            ),
        )
