"""Identify one run of an OS process, independent of the wall clock.

A pid alone is reused. ``psutil``'s ``create_time()`` disambiguates it,
but on Linux that value is the kernel boot time plus the process start
offset, and the boot time is itself derived from the wall clock: an NTP
correction or a resume moves the creation time reported for a process
that never restarted. Comparing it across time (or across processes)
can therefore declare a live process dead.

On Linux the start key below uses the boot id and the raw start offset
in clock ticks, neither of which a clock change touches. Elsewhere the
OS records an absolute creation time, so no key is needed and the
creation time is compared as before.
"""

from __future__ import annotations

from pathlib import Path
import sys

import psutil

_CREATE_TIME_TOLERANCE = 0.01
# Without a start key on Linux, a creation-time difference up to this
# many seconds may be a clock correction instead of a recycled pid.
_LINUX_CLOCK_SHIFT_TOLERANCE = 3600.0


def process_start_key(pid: int) -> str:
    """Return a clock-independent key for the process now named *pid*.

    Empty when the platform has no such key or it cannot be read.
    """
    if not sys.platform.startswith("linux"):
        return ""
    try:
        boot_id = (
            Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        )
        raw = Path(f"/proc/{int(pid)}/stat").read_bytes().decode("utf-8", "replace")
        # comm is parenthesised and may contain spaces or parentheses, so
        # count from the last ')': state is field 3, starttime field 22.
        ticks = int(raw[raw.rindex(")") + 2 :].split()[19])
    except (OSError, ValueError, IndexError):
        return ""
    return f"linux:{boot_id}:{ticks}" if boot_id else ""


def process_liveness(pid: int, create_time: float, start_key: str = "") -> bool | None:
    """Whether the recorded process run still exists.

    True: it is running. False: confirmed gone (no such pid, or the pid
    names another run). None: neither could be confirmed.
    """
    try:
        pid = int(pid)
        create_time = float(create_time)
    except (TypeError, ValueError):
        return None
    if pid <= 0 or create_time <= 0.0:
        return None
    try:
        actual = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return False
    except Exception:
        return None
    if start_key:
        current_key = process_start_key(pid)
        if current_key:
            return current_key == start_key
    difference = abs(actual - create_time)
    if difference < _CREATE_TIME_TOLERANCE:
        return True
    if sys.platform.startswith("linux") and difference <= _LINUX_CLOCK_SHIFT_TOLERANCE:
        return None
    return False


__all__ = ["process_liveness", "process_start_key"]
