"""Shared option parsing and output for ``:sessions pdf`` and ``:logs pdf``."""

from __future__ import annotations

import json
from typing import Any


def parse_pdf_options(parts: list[str]) -> tuple[list[str], dict[str, Any]] | None:
    """Split ``--max N|all`` and ``--full`` from the positional arguments.

    Returns None when an option is unknown or its value is not valid, so the
    caller can print its usage line.
    """
    positional: list[str] = []
    options: dict[str, Any] = {}
    items = iter(parts)
    for item in items:
        name, has_value, value = item.partition("=")
        name = name.lower()
        if name == "--full" and not has_value:
            options["full"] = True
        elif name == "--max":
            if not has_value:
                value = next(items, "")
            if value.lower() == "all":
                options["max_messages"] = 0
            elif value.isascii() and value.isdigit() and int(value) > 0:
                options["max_messages"] = int(value)
            else:
                return None
        elif item.startswith("--"):
            return None
        else:
            positional.append(item)
    return positional, options


def result_message(result: str) -> str:
    """Return the message of a tool response, without its base64 attachment."""
    try:
        return str(json.loads(result)["msg"])
    except (ValueError, KeyError, TypeError):
        return result


def export_session_pdf(
    store: Any, session_id: str, output_path: str, **options: Any
) -> str:
    """Export a stored session; ``options`` as from ``parse_pdf_options``."""
    from .tools.pdf_export_tool import export_messages

    messages = store.list_messages(session_id)
    times = store.list_message_times(session_id)
    if len(times) == len(messages):
        messages = [
            {**message, "created_at": created_at}
            for message, created_at in zip(messages, times)
        ]
    project = str(store.get_session(session_id).get("project") or "")
    return export_messages(
        messages,
        output_path,
        source=session_id,
        details=[item for item in (project, session_id) if item],
        **options,
    )
