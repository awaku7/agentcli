"""Session and command data for the GUI sidebar. Free of Qt for testing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..runtime.message_text import content_text
from ..runtime.session_store_keywords import session_title
from ..tools.pdf_export_html import format_time

LIST_LIMIT = 200
TITLE_CHARS = 120


@dataclass(frozen=True)
class SessionItem:
    session_id: str
    title: str
    meta: str
    folder: str


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())[:TITLE_CHARS]


def list_session_items(
    store: Any, *, query: str = "", workdir: str | None = None
) -> list[SessionItem]:
    """Return sessions that have a conversation, newest first.

    ``workdir`` limits the list to sessions last used in that folder.
    """
    rows = store.list_sessions(limit=None if query else LIST_LIMIT, workdir=workdir)
    if query:
        needle = query.casefold()
        # Every match, because the folder filter below must come before any limit.
        found = {row["session_id"] for row in store.search_sessions(query)}
        rows = [
            row
            for row in rows
            if row["session_id"] in found
            or needle in f"{row.get('summary') or ''} {row.get('keywords') or ''} "
            f"{row.get('first_message') or ''}".casefold()
        ][:LIST_LIMIT]
    return [
        SessionItem(
            session_id=row["session_id"],
            title=session_title(row, limit=TITLE_CHARS),
            meta=" · ".join(
                part
                for part in (
                    str(row.get("project") or ""),
                    format_time(row.get("last_activity_at") or row.get("created_at")),
                )
                if part
            ),
            folder=str(row.get("final_workdir") or row.get("project_path") or ""),
        )
        for row in rows
        if _one_line(row.get("first_message"))
    ]


def recent_conversation(
    store: Any, session_id: str, *, limit: int = 20
) -> list[tuple[str, str]]:
    """Return the last user and assistant messages as ``(role, text)``."""
    result: list[tuple[str, str]] = []
    for message in reversed(store.list_messages(session_id)):
        role = str(message.get("role") or "")
        text = content_text(message.get("content")).strip()
        if role in {"user", "assistant"} and text:
            result.append((role, text))
            if len(result) == limit:
                break
    return result[::-1]


def pdf_file_name(title: str) -> str:
    """Return a file name that every supported platform accepts."""
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', " ", title)
    return (" ".join(name.split())[:60].strip(" .") or "session") + ".pdf"


def list_commands() -> list[tuple[str, str, str]]:
    """Return ``(name, summary, usage)`` for built-in and tool commands."""
    from .. import tools
    from ..i18n import _
    from ..util_help import _static_help_catalog

    commands = {
        name: (str(info.get("summary") or ""), str(info.get("usage") or ""))
        for name, info in _static_help_catalog(tr=_).items()
    }
    try:
        for name in tools.list_dynamic_command_names():
            commands.setdefault(str(name).lstrip(":"), ("", ""))
    except Exception:
        pass
    return [(name, *commands[name]) for name in sorted(commands)]
