"""Braille spinner for the interactive CLI (ollama-like progress).

Safety-first design:

- Default ON. Opt out with ``UAGENT_SPINNER=0``. Any of
  ``UAGENT_SPINNER=0`` / ``UAGENT_SPINNER_OFF=1`` / ``NO_COLOR`` / non-TTY stderr / GUI / Web disables it,
  and the legacy ``[STATE]`` one-line display keeps working unchanged.
- stderr only, single-line ``\\r`` rewrite. Never touches stdout, so the
  streaming assistant text is never polluted.
- Leaves one final ``OK done`` line in scrollback on stop
  (disable with ``UAGENT_SPINNER_DONE=off``), so history stays visible
  after scrolling. Short CLI command-pending spinners are erased without a
  done line; ``UAGENT_SPINNER_DONE=on`` can retain those too. Stream start
  stays clean with no done line.
- Stops automatically when the first stream delta arrives
  (:func:`notify_stream_started`), when busy clears, when ``human_ask`` owns
  stdin, or when a prompt line is open — the same conditions the legacy
  ``print_status_line`` already respects.
- Windows legacy consoles (cp932) cannot render braille; fall back to ASCII
  ``|/-\\\\`` there. Disable entirely with ``UAGENT_SPINNER=0``.
"""

from __future__ import annotations

from contextlib import nullcontext
import os
import sys
import threading
import time

_FRAMES_BRAILLE = tuple("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
_FRAMES_ASCII = tuple("|/-\\")

_lock = threading.RLock()
_lifecycle_lock = threading.RLock()
_thread: threading.Thread | None = None
_stop = threading.Event()
_frame_index = 0
_DREW = False
_last_len = 0
_started_at: float | None = None
_last_label = ""
# Console-view mode: while the full-screen view renders the terminal,
# start/stop drive the view's spinner line instead of the stderr
# thread, and the done line goes to the view's output area.
_view_started_at: float | None = None
_view_label = ""
# Set by mark_failed() when the work the spinner tracks ended in an error;
# the final line then reads "NG failed ..." instead of "OK done ...".
_failed = False


def _active_console_view():
    try:
        from ..cli_impl.console_view import active_view

        return active_view()
    except Exception:
        return None


def _env_flag(name: str, *, default: bool = False) -> bool:
    try:
        from ..env_utils import env_get

        raw = (env_get(name, "") or "").strip().lower()
    except Exception:
        raw = (os.environ.get(name, "") or "").strip().lower()
    if raw == "":
        return bool(default)
    return raw in {"1", "true", "yes", "on"}


def spinner_enabled() -> bool:
    """Return True unless explicitly disabled and output is safe."""
    # Default ON: opt out with UAGENT_SPINNER=0.
    if not _env_flag("UAGENT_SPINNER", default=True):
        return False
    # Hard OFF switches (any one disables).
    if _env_flag("UAGENT_SPINNER_OFF", default=False):
        return False
    if _env_flag("NO_COLOR", default=False) or _env_flag(
        "UAGENT_NO_COLOR", default=False
    ):
        # NO_COLOR historically means "no decoration"; keep legacy [STATE] only.
        return False
    # Dumb terminals cannot handle CR rewrite; keep legacy [STATE] only.
    # Erase-only policy: stop() clears the line with spaces + CR, no newline,
    # so the next display starts cleanly on the same line.
    try:
        _term = (os.environ.get("TERM") or "").strip().lower()
    except Exception:
        _term = ""
    if _term in {"dumb", "unknown"}:
        return False
    try:
        from .. import core as _core

        if bool(getattr(_core, "IS_GUI", False)) or bool(
            getattr(_core, "_is_web", False)
        ):
            return False
    except Exception:
        pass
    try:
        import sys as _sys

        if bool(
            getattr(
                _sys.modules.get("uagent.core_impl.display", None), "_is_web", False
            )
        ):
            return False
    except Exception:
        pass
    try:
        if not sys.stderr.isatty():
            return False
    except Exception:
        return False
    return True


def _frames() -> tuple[str, ...]:
    """Braille when the console can render it, ASCII fallback otherwise."""
    try:
        enc = (getattr(sys.stderr, "encoding", "") or "").lower()
        if os.name == "nt" and ("cp932" in enc or "shift" in enc or "ansi" in enc):
            return _FRAMES_ASCII
        sys.stderr.write("")  # probe writability without visible output
        return _FRAMES_BRAILLE
    except Exception:
        return _FRAMES_ASCII


def _spinner_use_color() -> bool:
    """Mirror the [STATE] BUSY color policy so the spinner stays visible."""
    try:
        from ..env_utils import env_get as _env_get

        no_color = bool(_env_get("NO_COLOR") or _env_get("UAGENT_NO_COLOR"))
        status_color_env = (_env_get("UAGENT_STATUS_COLOR") or "").strip().lower()
    except Exception:
        no_color = False
        status_color_env = ""
    if status_color_env in ("0", "false", "no", "off"):
        return False
    if no_color:
        return False
    try:
        from .. import core as _core

        if bool(getattr(_core, "IS_GUI", False)):
            return False
    except Exception:
        pass
    try:
        if not sys.stderr.isatty():
            return False
    except Exception:
        return False
    return True


def _spinner_color() -> tuple[int, int]:
    """Return (ANSI foreground code, Windows console attribute) for the spinner."""
    try:
        from ..env_utils import env_get as _env_get

        configured = (_env_get("UAGENT_SPINNER_COLOR") or "").strip().lower()
    except Exception:
        configured = ""
    if configured:
        name = configured
    else:
        label = _current_label("").lower()
        name = (
            "magenta"
            if label.startswith("sub-agent:")
            else ("cyan" if label.startswith("tool:") else "yellow")
        )
    colors = {
        "black": (30, 0),
        "red": (31, 4),
        "green": (32, 2),
        "yellow": (33, 6),
        "blue": (34, 1),
        "magenta": (35, 5),
        "cyan": (36, 3),
        "white": (37, 7),
        "bright_black": (90, 0),
        "bright_red": (91, 4),
        "bright_green": (92, 2),
        "bright_yellow": (93, 6),
        "bright_blue": (94, 1),
        "bright_magenta": (95, 5),
        "bright_cyan": (96, 3),
        "bright_white": (97, 7),
    }
    return colors.get(name, colors["yellow"])


def _write_spinner_frame(text: str, pad: int) -> None:
    """Write one spinner frame using UAGENT_SPINNER_COLOR when enabled."""
    cr = chr(13)
    esc = chr(27)
    ansi_color, windows_color = _spinner_color()
    tail = (" " * pad) if pad > 0 else ""
    if not _spinner_use_color():
        sys.stderr.write(cr + text + tail)
        sys.stderr.flush()
        return
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(wintypes.DWORD(-12).value)
            invalid = wintypes.HANDLE(-1).value
            if handle and handle != invalid:

                class COORD(ctypes.Structure):
                    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

                class SMALL_RECT(ctypes.Structure):
                    _fields_ = [
                        (n, wintypes.SHORT) for n in ("Left", "Top", "Right", "Bottom")
                    ]

                class CSBI(ctypes.Structure):
                    _fields_ = [
                        ("dwSize", COORD),
                        ("dwCursorPosition", COORD),
                        ("wAttributes", wintypes.WORD),
                        ("srWindow", SMALL_RECT),
                        ("dwMaximumWindowSize", COORD),
                    ]

                info = CSBI()
                if kernel32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
                    old_attr = int(info.wAttributes)
                    kernel32.SetConsoleTextAttribute(
                        handle, (old_attr & 0xF0) | (windows_color | 0x08)
                    )
                    try:
                        data = cr + text + tail
                        written = wintypes.DWORD(0)
                        if not kernel32.WriteConsoleW(
                            handle, data, len(data), ctypes.byref(written), None
                        ):
                            sys.stderr.write(data)
                            sys.stderr.flush()
                    finally:
                        kernel32.SetConsoleTextAttribute(handle, old_attr)
                    return
        except Exception:
            pass
        sys.stderr.write(cr + text + tail)
        sys.stderr.flush()
        return
    sys.stderr.write(cr + esc + f"[{ansi_color}m" + text + esc + "[0m" + tail)
    sys.stderr.flush()


def _current_label(default: str = "...") -> str:
    try:
        from .. import core as _core

        with _core.status_lock:
            label = str(getattr(_core, "status_label", "") or "").strip()
        return label or default
    except Exception:
        return default


def _ok_to_draw() -> bool:
    """Mirror the guards in print_status_line so we never fight other output."""
    try:
        from .. import core as _core
    except Exception:
        return False
    try:
        with _core.human_ask_lock:
            if bool(getattr(_core, "human_ask_active", False)):
                return False
        if bool(getattr(_core, "_stream_line_open", False)):
            return False
        if bool(getattr(_core, "_prompt_line_open", False)):
            return False
        if bool(getattr(_core, "_reasoning_stream_open", False)):
            return False
        with _core.status_lock:
            if not bool(getattr(_core, "status_busy", False)):
                return False
    except Exception:
        return False
    return True


def _loop(interval: float, frames: tuple[str, ...]) -> None:
    global _frame_index, _DREW, _last_len, _last_label
    n = len(frames)
    while not _stop.wait(interval):
        if not spinner_enabled():
            continue
        if not _ok_to_draw():
            continue
        try:
            from .. import core as _core

            with _core.print_lock:
                if _stop.is_set() or not _ok_to_draw():
                    continue
                # Synchronize state changes with stop(). The output lock keeps
                # a frame from racing the final erase/done line; _lock keeps
                # stop() from taking a stale snapshot of _DREW/_last_len.
                with _lock:
                    if _stop.is_set():
                        continue
                    frame = frames[_frame_index % n]
                    _frame_index += 1
                    label = _current_label()
                    text = frame + " [" + label + "] ..."
                    pad = max(0, _last_len - len(text))
                    _write_spinner_frame(text, pad)
                    _DREW = True
                    _last_len = len(text)
                    _last_label = label
        except Exception:
            continue


def start(interval: float = 0.08) -> None:
    """Start the spinner thread (no-op when disabled)."""
    global _thread, _started_at, _last_label, _view_started_at, _view_label
    global _failed
    if not spinner_enabled():
        return
    view = _active_console_view()
    if view is not None:
        with _lock:
            if _view_started_at is None:
                _view_started_at = time.monotonic()
                _failed = False
            _view_label = _current_label()
        view.set_spinner(_view_label)
        return
    with _lifecycle_lock:
        with _lock:
            if _thread is not None and _thread.is_alive():
                return
            _stop.clear()
            _started_at = time.monotonic()
            _failed = False
            _last_label = _current_label()
            frames = _frames()
            _thread = threading.Thread(
                target=_loop,
                args=(interval, frames),
                name="uagent-spinner",
                daemon=True,
            )
            _thread.start()


def mark_failed() -> None:
    """Mark the current spinner session as failed.

    The next stop that leaves a final line writes ``NG failed [label]``
    instead of ``OK done [label]``, so an error (for example an LLM
    request that returned 404) is not reported as a success. The flag
    is cleared when a new spinner session starts or the line is written.
    """
    global _failed
    with _lock:
        _failed = True


def _take_failed() -> bool:
    global _failed
    with _lock:
        failed = _failed
        _failed = False
    return failed


def is_running() -> bool:
    """Whether a spinner worker is active (not necessarily drawing a frame)."""
    with _lifecycle_lock:
        with _lock:
            return _thread is not None and _thread.is_alive() and not _stop.is_set()


def _done_line_kept(label: str = "") -> bool:
    """Return True when the finished line should stay in scrollback."""
    try:
        from ..env_utils import env_get as _env_get

        raw = (_env_get("UAGENT_SPINNER_DONE") or "").strip().lower()
    except Exception:
        try:
            raw = (os.environ.get("UAGENT_SPINNER_DONE") or "").strip().lower()
        except Exception:
            raw = ""
    # Explicit opt-out/opt-in overrides the label-specific default.
    if raw in ("0", "false", "no", "off", "clear", "erase"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw:
        return True
    # A command's own output already records what happened; retaining a
    # synthetic "OK done [command_pending]" line makes :load/:cont appear to
    # leave a spinner behind after the command has completed.
    return label != "command_pending"


def _done_line_text(label: str, elapsed: float | None, *, failed: bool = False) -> str:
    """The plain text of the final line left when the spinner stops."""
    msg = "failed" if failed else "done"
    if label:
        msg = msg + " [" + label + "]"
    if elapsed is not None and elapsed >= 0:
        msg = msg + " in " + ("%.1fs" % (elapsed,))
    return ("NG " if failed else "OK ") + msg


def _write_done_line(
    label: str, elapsed: float | None, *, failed: bool = False
) -> None:
    """Write the final status line that stays in scrollback history."""
    nl = (chr(13) + chr(10)) if os.name == "nt" else chr(10)
    esc = chr(27)
    line = _done_line_text(label, elapsed, failed=failed)
    use_color = False
    try:
        use_color = _spinner_use_color()
    except Exception:
        use_color = False
    if not use_color:
        sys.stderr.write(line + nl)
        sys.stderr.flush()
        return
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(wintypes.DWORD(-12).value)
            invalid = wintypes.HANDLE(-1).value
            if handle and handle != invalid:

                class _C(ctypes.Structure):
                    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

                class _R(ctypes.Structure):
                    _fields_ = [
                        (n, wintypes.SHORT) for n in ("Left", "Top", "Right", "Bottom")
                    ]

                class _B(ctypes.Structure):
                    _fields_ = [
                        ("dwSize", _C),
                        ("dwCursorPosition", _C),
                        ("wAttributes", wintypes.WORD),
                        ("srWindow", _R),
                        ("dwMaximumWindowSize", _C),
                    ]

                info = _B()
                if kernel32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
                    old_attr = int(info.wAttributes)
                    kernel32.SetConsoleTextAttribute(
                        handle, (old_attr & 0xF0) | (0x0C if failed else 0x0A)
                    )
                    try:
                        data = line + nl
                        written = wintypes.DWORD(0)
                        if not kernel32.WriteConsoleW(
                            handle, data, len(data), ctypes.byref(written), None
                        ):
                            sys.stderr.write(data)
                            sys.stderr.flush()
                    finally:
                        kernel32.SetConsoleTextAttribute(handle, old_attr)
                    return
        except Exception:
            pass
        sys.stderr.write(line + nl)
        sys.stderr.flush()
        return
    color = "[31m" if failed else "[32m"
    sys.stderr.write(esc + color + line + esc + "[0m" + nl)
    sys.stderr.flush()


def stop(*, clear: bool = True, keep_last_line: bool | None = None) -> None:
    """Stop the spinner and erase its line. Always safe to call."""
    global _thread, _DREW, _last_len, _started_at, _last_label
    global _view_started_at, _view_label
    view = _active_console_view()
    if view is not None:
        with _lock:
            started = _view_started_at
            label = str(_view_label or "").strip() or _current_label(default="")
            _view_started_at = None
            _view_label = ""
        view.set_spinner(None)
        if started is not None:
            failed = _take_failed()
            keep = keep_last_line
            if keep is None:
                keep = _done_line_kept(label)
            if keep:
                elapsed = time.monotonic() - started
                from . import display_channel

                display_channel.post_segment(
                    "notice",
                    _done_line_text(label, elapsed, failed=failed) + "\n",
                )
        return
    # Serialize start/stop transitions. Keep the worker reference until it is
    # joined so a concurrent start cannot clear _stop and revive an old thread.
    with _lifecycle_lock:
        with _lock:
            th = _thread
            _stop.set()
        if th is not None:
            try:
                th.join(timeout=0.2)
            except Exception:
                pass

        # Resolve the terminal lock only after asking the worker to stop. A
        # worker already inside this lock may finish its frame; reading _DREW
        # afterwards ensures that frame is erased and gets its final line.
        try:
            from .. import core as _core

            output_lock = _core.print_lock
        except Exception:
            output_lock = nullcontext()

        with output_lock:
            with _lock:
                if _thread is th:
                    _thread = None
                drew = _DREW
                _DREW = False
                last_len = _last_len
                _last_len = 0
                label = str(_last_label or "").strip()
                if not label:
                    label = _current_label(default="")
                elapsed = (
                    time.monotonic() - float(_started_at)
                    if _started_at is not None
                    else None
                )
                _started_at = None
                _last_label = ""
            failed = _take_failed() if th is not None else False

            # Erase the drawn line, then leave one final line in scrollback
            # (e.g. "OK done [LLM] in 3.2s") so the work stays visible after
            # scroll. Never emit output when the spinner never drew.
            keep = keep_last_line
            if keep is None:
                try:
                    keep = _done_line_kept(label)
                except Exception:
                    keep = True
            if clear and drew:
                try:
                    width = max(int(last_len), 0) or 40
                    sys.stderr.write("\r" + (" " * width) + "\r")
                    sys.stderr.flush()
                    if keep:
                        _write_done_line(label, elapsed, failed=failed)
                except Exception:
                    pass


def notify_stream_started() -> None:
    """Stop spinning as soon as the first token arrives (ollama-style)."""
    try:
        # No done-line here: the answer itself stays in scrollback.
        stop(keep_last_line=False)
    except Exception:
        pass


def stop_quietly(*, clear: bool = True) -> None:
    """Best-effort spinner stop; never raises, never changes legacy output.

    The spinner draws on the same stderr line via CR rewrite.
    Call this before any print so the text does not stick to the spinner
    frame like "⠧ [LLM:auto] ...[INFO] ...". Unlike a normal stop, this does
    not leave an ``OK done`` line behind, since callers are about to write
    other output at the current cursor position. Always safe: no-op when
    disabled or never drew.
    """
    try:
        stop(clear=clear, keep_last_line=False)
    except Exception:
        pass


def paused():
    """Context manager: clear the spinner line while other output prints.

    Usage:
        with spinner.paused():
            print("[TOOL] ...")

    Stops the thread, erases the drawn line, yields, then restarts only
    when still BUSY. Always safe: no-op when disabled or never drew.
    """
    from contextlib import contextmanager as _cm

    @_cm
    def _inner():
        try:
            # Pausing is for writing unrelated output, so never leave a
            # completion line at the cursor before that output is printed.
            stop(clear=True, keep_last_line=False)
        except Exception:
            pass
        try:
            yield
        finally:
            try:
                from .. import core as _core

                busy = bool(getattr(_core, "status_busy", False))
            except Exception:
                busy = False
            if busy:
                try:
                    start()
                except Exception:
                    pass

    return _inner()
