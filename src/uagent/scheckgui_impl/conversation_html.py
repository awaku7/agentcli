"""HTML for the parts of a conversation in the GUI output pane. Free of Qt widgets.

Qt's rich text knows only part of HTML and CSS: backgrounds and borders of blocks are
done with tables, and relative font sizes follow the pane's font size setting.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from html import escape

SUMMARY_CHARS = 110
_ALIGN = re.compile(r'(<t[hd]) style="text-align:(left|center|right)"')
_CODE_BLOCK = re.compile(r"<pre><code[^>]*>(.*?)</code></pre>", re.S)


@dataclass(frozen=True)
class Style:
    """Fonts and colours, taken from the pane so that every theme works."""

    text_fonts: str
    fixed_fonts: str
    text: str
    muted: str
    panel: str
    border: str
    accent: str
    message: str
    failure: str

    def page(self, body: str) -> str:
        return (
            "<html><head><style>"
            f"body {{ font-family: {self.text_fonts}; font-size: large;"
            f" color: {self.text}; }}"
            "h1 { font-size: xx-large; } h2 { font-size: x-large; }"
            "h3, h4, h5, h6 { font-size: large; }"
            f"code, pre {{ font-family: {self.fixed_fonts}; font-size: medium; }}"
            f"code {{ background-color: {self.panel}; }}"
            f"th {{ background-color: {self.panel}; }}"
            f"th, td.cell {{ border: 1px solid {self.border}; }}"
            f"a {{ color: {self.accent}; }}"
            f"blockquote {{ color: {self.muted}; }}"
            f"</style></head><body>{body}</body></html>"
        )

    def _panel(self, body: str, color: str) -> str:
        return (
            f'<table width="100%" cellspacing="0" cellpadding="8" bgcolor="{color}"'
            ' style="margin-top: 8px; margin-bottom: 8px;">'
            f"<tr><td>{body}</td></tr></table>"
        )

    def _pre(self, escaped: str) -> str:
        return f'<pre style="white-space: pre-wrap; margin: 0;">{escaped}</pre>'

    def answer(self, text: str, render: Callable[[str], str]) -> str:
        html = render(text)
        html = html.replace(
            "<table>",
            '<table cellspacing="0" cellpadding="6" style="border-collapse: collapse; margin-top: 8px; margin-bottom: 8px;">',
        )
        # Qt ignores the borders of the style sheet on cells with a style of their own.
        html = _ALIGN.sub(r'\1 align="\2"', html).replace("<td", '<td class="cell"')
        html = _CODE_BLOCK.sub(
            lambda match: self._panel(self._pre(match.group(1).rstrip()), self.panel),
            html,
        )
        return self.page(html)

    def user(self, text: str) -> str:
        body = escape(text.strip()).replace("\n", "<br>")
        return self.page(self._panel(body, self.message))

    def fold(self, block_id: int, summary: str, body: str | None, failed: bool) -> str:
        """A clickable line, with ``body`` below it when it is open."""
        arrow = "\u25b8" if body is None else "\u25be"
        color = self.failure if failed else self.muted
        html = (
            f'<a href="uag-fold:{block_id}" style="text-decoration: none;'
            f' color: {color}; font-size: medium;">{arrow} {escape(summary)}</a>'
        )
        if body is not None:
            html += self._panel(self._pre(escape(body)), self.panel)
        return self.page(html)


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SUMMARY_CHARS else text[:SUMMARY_CHARS] + "\u2026"


def tool_summary(text: str) -> str:
    """Name the latest call, and how many came before it.

    Lines that belong to a call are indented or start with a box character.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    calls = [line for line in lines if line[0] not in " \t\u2514\u2502"] or lines
    if not calls:
        return ""
    more = f"  (+{len(calls) - 1})" if len(calls) > 1 else ""
    return _shorten(calls[-1]) + more


def reasoning_summary(text: str) -> str:
    return _shorten(text.strip()[: SUMMARY_CHARS * 4])
