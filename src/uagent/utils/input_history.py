"""Read and append the input history file shared by the CLI, GUI and Web UI.

The format is prompt_toolkit's ``FileHistory``: a ``# timestamp`` line followed by
one ``+`` line per line of the entry.
"""

from __future__ import annotations

import datetime
from pathlib import Path

from .paths import get_history_file_path


def parse_input_history(text: str) -> list[str]:
    """Return the entries, oldest first.

    ``+`` lines without a ``#`` header come from older GUI and Web versions, which
    wrote one single-line entry per line; they stay separate entries.
    """
    entries: list[str] = []
    block: list[str] | None = None

    def finish() -> None:
        entry = "\n".join(block or []).strip()
        if entry:
            entries.append(entry)

    for line in text.split("\n"):
        line = line.rstrip("\r")
        if line.startswith("+"):
            if block is not None:
                block.append(line[1:])
            elif line[1:].strip():
                entries.append(line[1:].strip())
            continue
        finish()
        block = [] if line.startswith("#") else None
    finish()
    return entries


def load_input_history(path: Path | None = None) -> list[str]:
    try:
        path = path or get_history_file_path()
        return parse_input_history(path.read_bytes().decode("utf-8", errors="replace"))
    except OSError:
        return []


def append_input_history(text: str, path: Path | None = None) -> None:
    """Add one entry, keeping its line breaks; repeating the last one is a no-op."""
    entry = text.replace("\r", "").strip()
    if not entry:
        return
    path = path or get_history_file_path()
    if load_input_history(path)[-1:] == [entry]:
        return
    lines = "".join(f"+{line}\n" for line in entry.split("\n"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as history:
        history.write(
            f"\n# {datetime.datetime.now()}\n{lines}".encode("utf-8", errors="replace")
        )
