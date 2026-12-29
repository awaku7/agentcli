"""HTML for the parts of a conversation in the GUI output pane. Free of Qt widgets.

Qt's rich text knows only part of HTML and CSS: backgrounds and borders of blocks are
done with tables, and relative font sizes follow the pane's font size setting.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from html import escape, unescape

from .code_color import Highlighter

SUMMARY_CHARS = 110
_ALIGN = re.compile(r'(<t[hd]) style="text-align:(left|center|right)"')
_CODE_BLOCK = re.compile(
    r'<pre><code(?: class="language-([^"]*)")?>(.*?)</code></pre>', re.S
)

_TOOL_ROLES = {
    "tool_success": "added",
    "tool_failure": "removed",
    "tool_warning": "warning",
    "tool_diff_add": "added",
    "tool_diff_del": "removed",
}
LIGHT = {
    "code": "#9a3b2e",
    "keyword": "#7c3aa6",
    "string": "#2e7031",
    "number": "#a84f08",
    "name": "#1d5fa8",
    "comment": "#6b7280",
    "added": "#15803d",
    "removed": "#b91c1c",
    "warning": "#a16207",
}
DARK = {
    "code": "#f0a394",
    "keyword": "#cda6e8",
    "string": "#9bd19d",
    "number": "#f0b27a",
    "name": "#8fc1f2",
    "comment": "#9ca3af",
    "added": "#7fd49a",
    "removed": "#f08a7e",
    "warning": "#e6c35c",
}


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
    colors: Mapping[str, str]  # by role, see DARK and LIGHT
    mermaid_theme: str = "default"
    mermaid_contrast_colors: tuple[str, str] | None = None

    def page(self, body: str) -> str:
        return (
            "<html><head><style>"
            f"body {{ font-family: {self.text_fonts}; font-size: large;"
            f" color: {self.text}; }}"
            f"h1, h2, h3, h4, h5, h6 {{ color: {self.accent}; }}"
            "h1 { font-size: xx-large; } h2 { font-size: x-large; }"
            "h3, h4, h5, h6 { font-size: large; }"
            f"code, pre {{ font-family: {self.fixed_fonts}; font-size: medium; }}"
            f"code {{ background-color: {self.panel};"
            f" color: {self.colors['code']}; }}"
            f"th {{ background-color: {self.message}; }}"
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

    def _code(
        self,
        match: re.Match[str],
        highlight: Highlighter | None,
        render_mermaid: Callable[[str, str, tuple[str, str] | None], str | None] | None,
    ) -> str:
        language, escaped = match.group(1) or "", match.group(2).rstrip()
        if language.lower() in {"mermaid", "mmd"} and render_mermaid is not None:
            try:
                image_url = render_mermaid(
                    unescape(escaped), self.mermaid_theme, self.mermaid_contrast_colors
                )
            except Exception:
                image_url = None
            if image_url:
                image = (
                    f'<img src="{escape(image_url, quote=True)}" alt="Mermaid diagram">'
                )
                return self._panel(image, self.panel)
        colored = None
        if highlight is not None:
            colored = highlight(unescape(escaped), unescape(language), self.colors)
        return self._panel(self._pre(colored or escaped), self.panel)

    def answer(
        self,
        text: str,
        render: Callable[[str], str],
        highlight: Highlighter | None = None,
        render_mermaid: (
            Callable[[str, str, tuple[str, str] | None], str | None] | None
        ) = None,
    ) -> str:
        html = render(text)
        html = html.replace(
            "<table>",
            '<table cellspacing="0" cellpadding="6" style="border-collapse: collapse; margin-top: 8px; margin-bottom: 8px;">',
        )
        # Qt ignores the borders of the style sheet on cells with a style of their own.
        html = _ALIGN.sub(r'\1 align="\2"', html).replace("<td", '<td class="cell"')
        html = _CODE_BLOCK.sub(
            lambda match: self._code(match, highlight, render_mermaid), html
        )
        return self.page(html)

    def user(self, text: str) -> str:
        body = escape(text.strip()).replace("\n", "<br>")
        return self.page(self._panel(body, self.message))

    def trace(self, parts: Sequence[tuple[str, str]]) -> str:
        """Tool output, coloured by what each line is."""
        html = []
        for kind, text in parts:
            role = _TOOL_ROLES.get(kind)
            for line in text.splitlines():
                shown = escape(line)
                if role is not None:
                    shown = f'<span style="color: {self.colors[role]};">{shown}</span>'
                elif line.startswith("["):
                    shown = f'<span style="color: {self.accent};">{shown}</span>'
                html.append(shown)
        return "\n".join(html)

    def fold(
        self, block_id: int, summary: str, body: str | None, status: str | None
    ) -> str:
        """A clickable line, with ``body`` (HTML) below it when it is open."""
        arrow = "\u25b8" if body is None else "\u25be"
        color = self.colors["removed"] if status == "removed" else self.muted
        mark = ""
        if status is not None:
            mark = (
                f'<span style="color: {self.colors[status]}; font-size: x-large;">'
                "\u2022</span> "
            )
        html = (
            f'<a href="uag-fold:{block_id}" style="text-decoration: none;'
            f' color: {color}; font-size: medium;">{arrow} {mark}{escape(summary)}</a>'
        )
        if body is not None:
            html += self._panel(self._pre(body), self.panel)
        return self.page(html)


def tool_status(kinds: Sequence[str]) -> str | None:
    """Return the colour role for the worst result among ``kinds``."""
    for kind in ("tool_failure", "tool_warning", "tool_success"):
        if kind in kinds:
            return _TOOL_ROLES[kind]
    return None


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
