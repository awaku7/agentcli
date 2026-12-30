"""Tell the user about OS timers that could not run.

``scheduled_launch.py`` leaves a record next to the timer's payload. The first
running CLI or GUI process that finds it takes it and shows it.
"""

from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from pathlib import Path

from .models import parse_iso_datetime, utc_now
from .os_payload import scheduled_payload_directory

# On Windows, a payload still there this long after its time belongs to a job
# that never started: its task gives up on a missed start after seven days.
# Other systems may start a missed job at any later time.
_MISSED_STARTS_EXPIRE = os.name == "nt"
_NEVER_STARTED_AFTER = timedelta(days=8)
_MAX_RECORD_BYTES = 1_000_000


def _take(path: Path) -> dict[str, str] | None:
    """Read a file and remove it; None when another process was faster."""
    claimed = path.with_name(f".{path.name}.{os.getpid()}.shown")
    try:
        os.replace(path, claimed)
    except OSError:
        return None
    try:
        with open(claimed, encoding="utf-8") as stream:
            record = json.loads(stream.read(_MAX_RECORD_BYTES))
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}
    finally:
        claimed.unlink(missing_ok=True)


def _one_line(text: object, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _reason(record: dict[str, str]) -> str:
    """UAG's last own error message, or else the last line of the errors."""
    from ..i18n import _

    # A console gets "\r" where the busy line is replaced.
    output = str(record.get("output") or "").replace("\r", "\n")
    marker = rf"^(?:\[FATAL\]|\[[^\]\n]* Error\]|{re.escape(_('[Network Error]'))})"
    found = list(re.finditer(marker, output, re.MULTILINE))
    if found:
        return output[found[-1].start() :].split("\n[", 1)[0]
    lines = str(record.get("error") or "").splitlines()
    return next((line for line in reversed(lines) if line.strip()), "")


def _line(record: dict[str, str], error: str) -> str:
    from ..i18n import _

    label = record.get("label") or record.get("on_timeout_prompt") or ""
    return _("[timer] A timer could not run: %(label)s (%(error)s)") % {
        "label": _one_line(label or record.get("message") or "?", 80),
        "error": _one_line(error, 300) or "?",
    }


def _never_started(path: Path) -> bool:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        due_at = parse_iso_datetime(payload["due_at"])
    except (OSError, ValueError, KeyError, TypeError):
        # A payload of an earlier version does not say when it was due.
        return False
    return due_at + _NEVER_STARTED_AFTER < utc_now()


def take_failed_timer_lines() -> list[str]:
    """The lines to show for failed timers; each is returned once."""
    directory = scheduled_payload_directory()
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    lines: list[str] = []
    for name in names:
        path = directory / name
        if name.startswith("."):
            continue
        if name.endswith(".failed"):
            record = _take(path)
            if record is None:
                continue
            # The run stopped before it took the payload, which nobody needs now.
            path.with_suffix(".json").unlink(missing_ok=True)
            lines.append(_line(record, _reason(record)))
        elif (
            _MISSED_STARTS_EXPIRE and name.endswith(".json") and _never_started(path)
        ):
            record = _take(path)
            if record is not None:
                lines.append(_line(record, "the OS never started it"))
    return lines


__all__ = ["take_failed_timer_lines"]
