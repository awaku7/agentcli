"""Syntax colours for code in answers. Free of Qt for testing."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from html import escape
from typing import Any

# Larger blocks would hold up the window while they are analysed.
MAX_CHARS = 20_000

# Pygments token type -> role; the closest parent decides.
_ROLES = {
    "Token.Keyword": "keyword",
    "Token.Operator.Word": "keyword",
    "Token.Name.Tag": "keyword",
    "Token.Literal.String": "string",
    "Token.Literal.Number": "number",
    "Token.Keyword.Constant": "number",
    "Token.Name.Function": "name",
    "Token.Name.Class": "name",
    "Token.Name.Decorator": "name",
    "Token.Name.Attribute": "name",
    "Token.Name.Builtin": "name",
    "Token.Comment": "comment",
    "Token.Generic.Inserted": "added",
    "Token.Generic.Deleted": "removed",
    "Token.Generic.Subheading": "name",
    "Token.Generic.Heading": "name",
}

Highlighter = Callable[[str, str, Mapping[str, str]], "str | None"]


def _role(token: Any) -> str | None:
    while token is not None:
        role = _ROLES.get(str(token))
        if role is not None:
            return role
        token = token.parent
    return None


def highlight(code: str, language: str, colors: Mapping[str, str]) -> str | None:
    """Return ``code`` as escaped HTML with colours, or None when it has none."""
    if not language or len(code) > MAX_CHARS:
        return None
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound

    try:
        lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
    except ClassNotFound:
        return None
    parts = []
    for token, text in lexer.get_tokens(code):
        color = colors.get(_role(token) or "")
        part = escape(text)
        parts.append(f'<span style="color: {color};">{part}</span>' if color else part)
    return "".join(parts)


def load_highlighter() -> Highlighter | None:
    """Return ``highlight``, installing Pygments if allowed, or None without it."""
    try:
        import pygments  # noqa: F401
    except ImportError:
        from .._pip_auto import install_with_status

        if not install_with_status("pygments", "pygments", display_name="pygments"):
            return None
    return highlight
