"""Interactive input UI helpers (split from cli.py)."""

from __future__ import annotations

import getpass
import os
import sys
import threading
from typing import Any

from ..i18n import _
from .. import core
from .. import util_tools as tools_util
from .prompt_session import (
    _create_prompt_output,
    _get_prompt_session,
    _reset_prompt_sessions,
)
from .state import _CLI_SHUTDOWN


def _exit_prompt_application(app: Any) -> None:
    """Best-effort exit for a prompt_toolkit application.

    The normal prompt watcher runs in a separate thread.  The prompt can
    finish between checking its state and calling ``Application.exit``; in
    that race prompt_toolkit raises ``Application is not running`` (or
    ``Return value already set``).  Neither condition is actionable for the
    watcher, and allowing the exception to escape only produces a noisy
    traceback from the daemon thread.
    """
    if app is None:
        return
    try:
        if not getattr(app, "is_running", False):
            return
        app.exit(result=None)
    except Exception:
        # This is a best-effort cross-thread cancellation path.  The prompt
        # has already stopped (or is stopping) when this happens.
        return


def _normalize_pasted_text(value: str) -> str:
    """Normalize CRLF/CR delivered by terminals into prompt newlines."""
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _make_prompt_key_bindings() -> Any:
    """Return prompt_toolkit bindings shared by normal and reply prompts."""
    try:
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.keys import Keys
    except Exception:
        return None
    kb = KeyBindings()

    @kb.add("escape", eager=True)
    def _cancel(event: Any) -> None:
        # Ask prompt_toolkit to propagate the cancellation through its
        # Application future instead of raising from the key handler.  A
        # direct raise is reported by prompt_toolkit as "Unhandled exception
        # in event loop" before stdin_loop gets a chance to handle it.
        # ESC cancels only the current prompt; KeyboardInterrupt is Ctrl-C.
        event.app.exit(result=None)

    @kb.add("up", eager=True)
    def _history_or_cursor_up(event: Any) -> None:
        buffer = event.current_buffer
        # When the completion menu is open, Up/Down belong to completion
        # navigation.  This binding is eager, so delegate explicitly instead
        # of accidentally replacing the completion selection with history.
        if buffer.complete_state is not None:
            buffer.complete_previous()
            return
        document = buffer.document
        if document.cursor_position_row == 0:
            before = buffer.text
            buffer.history_backward()
            if buffer.text != before and buffer.document.line_count > 1:
                buffer.cursor_position = 0
        else:
            buffer.cursor_up()

    @kb.add("down", eager=True)
    def _history_or_cursor_down(event: Any) -> None:
        buffer = event.current_buffer
        if buffer.complete_state is not None:
            buffer.complete_next()
            return
        document = buffer.document
        if document.cursor_position_row == document.line_count - 1:
            before = buffer.text
            buffer.history_forward()
            if buffer.text != before and buffer.document.line_count > 1:
                buffer.cursor_position = 0
        else:
            buffer.cursor_down()

    @kb.add(Keys.BracketedPaste)
    def _safe_paste(event: Any) -> None:
        data = _normalize_pasted_text(event.data)
        event.current_buffer.insert_text(tools_util.strip_surrogates(data))

    pending_high = ""

    @kb.add("<any>")
    def _safe_insert(event: Any) -> None:
        # Some Windows input paths deliver a surrogate pair in two key events.
        # Keep a high surrogate until the low surrogate arrives; replacing it
        # immediately would turn a valid emoji into a question mark.
        nonlocal pending_high
        data = pending_high + event.data
        pending_high = ""
        if data and 0xD800 <= ord(data[-1]) <= 0xDBFF:
            pending_high = data[-1]
            data = data[:-1]
        if data:
            event.current_buffer.insert_text(tools_util.strip_surrogates(data))

    return kb


def _prompt_toolkit_input(
    prompt: str, *, is_password: bool = False, reply: bool = False
) -> str | None:
    session = _get_prompt_session(reply=reply)
    if session is None:
        return None

    try:
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.patch_stdout import patch_stdout
        from prompt_toolkit.keys import Keys
    except Exception:
        KeyBindings = None  # type: ignore[assignment]
        patch_stdout = None  # type: ignore

    kb = None
    if KeyBindings is not None:
        kb = KeyBindings()

        @kb.add("escape", eager=True)
        def _cancel(event: Any) -> None:
            # Raising from a prompt_toolkit key handler makes the exception
            # look like an event-loop failure.  Let Application.run()
            # propagate it via its normal exception path instead.
            # ESC cancels only the current prompt; KeyboardInterrupt is Ctrl-C.
            event.app.exit(result=None)

        @kb.add("up", eager=True)
        def _history_or_cursor_up(event: Any) -> None:
            buffer = event.current_buffer
            if buffer.complete_state is not None:
                buffer.complete_previous()
                return
            document = buffer.document
            if document.cursor_position_row == 0:
                before = buffer.text
                buffer.history_backward()
                # For recalled multiline entries, start editing at the first
                # line. Keep prompt_toolkit's normal behavior for one-line
                # history entries (cursor at the end).
                if buffer.text != before and "\n" in buffer.text:
                    buffer.cursor_position = 0
            else:
                buffer.cursor_up()

        @kb.add("down", eager=True)
        def _history_or_cursor_down(event: Any) -> None:
            buffer = event.current_buffer
            if buffer.complete_state is not None:
                buffer.complete_next()
                return
            document = buffer.document
            if document.cursor_position_row == document.line_count - 1:
                before = buffer.text
                buffer.history_forward()
                if buffer.text != before and "\n" in buffer.text:
                    buffer.cursor_position = 0
            else:
                buffer.cursor_down()

        @kb.add(Keys.BracketedPaste)
        def _safe_paste(event: Any) -> None:
            data = _normalize_pasted_text(event.data)
            event.current_buffer.insert_text(tools_util.strip_surrogates(data))

        pending_high = ""

        @kb.add("<any>")
        def _safe_insert(event: Any) -> None:
            # Windows may deliver a valid surrogate pair in two key events.
            nonlocal pending_high
            data = pending_high + event.data
            pending_high = ""
            if data and 0xD800 <= ord(data[-1]) <= 0xDBFF:
                pending_high = data[-1]
                data = data[:-1]
            if data:
                event.current_buffer.insert_text(tools_util.strip_surrogates(data))

    # A tool (most notably human_ask) can start while the normal prompt is
    # already inside prompt_toolkit's blocking prompt(). In that case the
    # stdin_loop cannot notice the state change until prompt() returns, while
    # the tool is waiting for the same stdin. Watch the shared state and
    # terminate the normal prompt as soon as a tool round takes ownership.
    # Reply prompts own stdin only while their ask is live: Background Job
    # requests end with their job, and a plain human_ask can also be
    # answered from another channel (Nostr remote / bitchat bridges).
    stop_watching = threading.Event()
    watcher: threading.Thread | None = None
    reply_job_id = getattr(core, "human_ask_job_id", None) if reply else None
    prompt_app = getattr(session, "app", None)
    watcher_interrupted = False

    def _interrupt_when_stale() -> None:
        nonlocal watcher_interrupted
        while not stop_watching.wait(0.05):
            try:
                if _CLI_SHUTDOWN.is_set():
                    app = prompt_app
                    _exit_prompt_application(app)
                    return
                with core.human_ask_lock:
                    if reply_job_id:
                        interrupted = bool(
                            not core.human_ask_active
                            or getattr(core, "human_ask_job_id", None) != reply_job_id
                        )
                    elif reply:
                        # A plain human_ask reply prompt owns stdin only
                        # while its ask is pending. The ask can also be
                        # answered from another channel (the Nostr remote
                        # and bitchat bridges put the reply into the same
                        # queue); once that happens this prompt is stale
                        # and must be withdrawn.
                        interrupted = not core.human_ask_active
                    else:
                        interrupted = bool(core.human_ask_active)
                if not interrupted:
                    continue
                app = prompt_app
                if app is not None:
                    # None tells stdin_loop to discard the stale prompt
                    # and render whatever prompt is current now.
                    watcher_interrupted = True
                    _exit_prompt_application(app)
                return
            except Exception:
                return

    watcher = threading.Thread(
        target=_interrupt_when_stale,
        name="prompt-toolkit-state-watcher",
        daemon=True,
    )
    watcher.start()

    try:
        if patch_stdout is not None:
            with patch_stdout():
                result = session.prompt(
                    prompt, is_password=is_password, key_bindings=kb
                )
        else:
            result = session.prompt(prompt, is_password=is_password, key_bindings=kb)
        if result is None and (not reply or reply_job_id or watcher_interrupted):
            # Recreate applications exited because input ownership changed.
            _reset_prompt_sessions()
        elif result is not None and not is_password:
            result = tools_util.strip_surrogates(result)
        return result
    except EOFError:
        raise
    except KeyboardInterrupt:
        _reset_prompt_sessions()
        return None
    except Exception:
        # Do not reuse a PromptSession whose Application/input context failed.
        _reset_prompt_sessions()
        return None
    finally:
        if watcher is not None:
            stop_watching.set()
            watcher.join(timeout=0.2)


def _clear_abandoned_prompt(prompt: str = "") -> None:
    """Erase a prompt line that was abandoned when work became busy."""
    try:
        with core.print_lock:
            # Do not emit CSI 2K here. Some Windows console wrappers render
            # unsupported ANSI sequences literally as `?[2K`.
            width = max(80, len(prompt) + 1)
            sys.stdout.write("\r" + (" " * width) + "\r")
            sys.stdout.flush()
    except Exception:
        pass


def _flush_stdin_input_buffer() -> None:
    """Best-effort flush of *pending* user keystrokes before a prompt.

    Purpose: prevent "typeahead" (keys pressed while the app is busy) from being
    consumed by the next human_ask/input/getpass prompt.

    Strategy:
    - Windows: drain console keyboard buffer via msvcrt.kbhit/getwch.
    - POSIX: drain readable bytes from stdin (non-blocking) when stdin is a TTY.

    Notes:
    - This is best-effort and silently ignores failures.
    - We intentionally use this only when replying to human_ask (see stdin_loop)
      to reduce the chance of discarding intended normal prompt input.
    """

    # Windows
    if os.name == "nt":
        try:
            import msvcrt  # type: ignore

            while msvcrt.kbhit():
                try:
                    msvcrt.getwch()
                except Exception:
                    try:
                        msvcrt.getch()
                    except Exception:
                        break
        except Exception:
            pass
        return

    # POSIX
    try:
        import os as _os
        import select

        if not sys.stdin.isatty():
            return

        fd = sys.stdin.fileno()
        while True:
            r, _w, _x = select.select([fd], [], [], 0)
            if not r:
                break
            try:
                _os.read(fd, 4096)
            except Exception:
                break
    except Exception:
        pass


def _can_use_textarea() -> bool:
    """Check whether the multiline editor is available, installing it if needed."""
    if not sys.stdin.isatty():
        return False

    try:
        from prompt_toolkit.widgets import TextArea  # noqa: F401
        from prompt_toolkit.application import Application  # noqa: F401

        return True
    except ImportError:
        # prompt-toolkit is an allow-listed optional dependency.  Use the
        # shared installer rather than silently disabling the `f` shortcut.
        try:
            from .._pip_auto import auto_install

            if not auto_install("prompt-toolkit", "prompt_toolkit"):
                return False
            from prompt_toolkit.widgets import TextArea  # noqa: F401
            from prompt_toolkit.application import Application  # noqa: F401

            return True
        except Exception:
            return False


def _normalize_multiline_text(text: str) -> str:
    """Normalize pasted CRLF/CR line endings for the multiline editor."""
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def _insert_multiline_paste(buffer: Any, text: str) -> None:
    """Insert pasted text, replacing a selected range when present."""
    pasted = _normalize_multiline_text(tools_util.strip_surrogates(str(text)))
    if not pasted:
        return
    if buffer.selection_state is not None:
        buffer.cut_selection()
    buffer.insert_text(pasted)


def _copy_multiline_selection(buffer: Any, clipboard: Any) -> bool:
    """Copy the active text selection; return False when none exists."""
    selection_state = buffer.selection_state
    if selection_state is None:
        return False
    try:
        clipboard.set_data(buffer.copy_selection())
    finally:
        # Buffer.copy_selection() clears the selection; keep it visible
        # like a conventional editor's Ctrl+C behavior.
        buffer.selection_state = selection_state
    return True


def _handle_multiline_ctrl_c(event: Any) -> None:
    """Copy a selected range, or cancel the standalone editor."""
    if not _copy_multiline_selection(event.app.current_buffer, event.app.clipboard):
        # Preserve Ctrl+C as a cancel shortcut when nothing is selected;
        # Esc remains the explicit cancel key.
        event.app.exit(result=None)


def _multiline_editor(
    initial_text: str = "", *, reply_label: str | None = None
) -> str | None:
    """Open a prompt_toolkit TextArea for multiline editing (non-fullscreen).

    Returns the entered text, or None if cancelled.
    """
    from prompt_toolkit import Application
    from prompt_toolkit.application import get_app
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.keys import Keys
    from prompt_toolkit.layout import HSplit, Layout, Window, WindowAlign
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.mouse_events import MouseButton, MouseEventType
    from prompt_toolkit.widgets import TextArea as TA
    from .console_view import (
        _current_rule_label,
        _current_model_name,
        _localized_datetime_label,
        _make_rule_text,
        _rule_styles,
        _make_clipboard,
        _read_system_clipboard,
    )

    kb = KeyBindings()

    @kb.add(Keys.BracketedPaste)
    def _safe_paste(event: Any) -> None:
        _insert_multiline_paste(event.current_buffer, event.data)

    def _paste_from_clipboard(app: Any) -> None:
        try:
            pasted = _read_system_clipboard()
        except Exception:
            pasted = None
        if pasted is None:
            try:
                pasted = app.clipboard.get_data().text
            except Exception:
                pasted = ""
        _insert_multiline_paste(app.current_buffer, pasted)

    @kb.add("c-v")
    def _paste(event: Any) -> None:
        _paste_from_clipboard(event.app)

    @kb.add("c-c")
    def _copy_or_cancel(event: Any) -> None:
        _handle_multiline_ctrl_c(event)

    def _submit(event: Any) -> None:
        event.app.exit(result=_normalize_multiline_text(textarea.text))

    # Ctrl+X to submit (Alt+Enter removed; Ctrl+Enter is indistinguishable from Enter on most terminals)
    kb.add("c-x")(_submit)

    @kb.add("escape")  # Esc to cancel
    def _cancel(event: Any) -> None:
        event.app.exit(result=None)

    textarea = TA(
        text=_normalize_multiline_text(initial_text),
        multiline=True,
        focusable=True,
        style="bg:#222222 #ffffff",
        height=10,
    )

    # prompt_toolkit routes right-clicks to the focused control while
    # mouse_support is enabled, so the terminal emulator never gets a
    # chance to perform its usual right-click paste.  Preserve the
    # TextArea's normal click/selection behavior and handle right-button
    # release as a clipboard paste.
    original_mouse_handler = textarea.control.mouse_handler
    application: Any = None

    def _mouse_handler(mouse_event: Any) -> Any:
        if (
            mouse_event.button == MouseButton.RIGHT
            and mouse_event.event_type == MouseEventType.MOUSE_UP
        ):
            if application is not None:
                _paste_from_clipboard(application)
            return None
        return original_mouse_handler(mouse_event)

    textarea.control.mouse_handler = _mouse_handler

    footer = Window(
        FormattedTextControl(" [multiline] Ctrl+X: send  |  Esc: cancel"),
        height=1,
        align=WindowAlign.LEFT,
        style="bg:#444444 #ffffff",
    )

    rule_color = _rule_styles()["rule"]
    rule_style = f"bg:#444444 {rule_color}" if rule_color else ""

    def _rule_width() -> int:
        try:
            return get_app().output.get_size().columns
        except Exception:
            return 80

    def _upper_rule_text() -> str:
        return _make_rule_text(
            _current_rule_label(reply_label),
            _localized_datetime_label(),
            _rule_width(),
        )

    def _lower_rule_text() -> str:
        model_name = _current_model_name()
        right_label = f"Model: {model_name}" if model_name else ""
        return _make_rule_text("", right_label, _rule_width())

    upper_rule = Window(
        FormattedTextControl(_upper_rule_text),
        height=1,
        char="─",
        style=rule_style,
    )
    lower_rule = Window(
        FormattedTextControl(_lower_rule_text),
        height=1,
        char="─",
        style=rule_style,
    )

    layout = Layout(
        HSplit([upper_rule, textarea, lower_rule, footer]),
        focused_element=textarea,
    )

    app = Application(
        layout=layout,
        key_bindings=kb,
        output=_create_prompt_output(),
        clipboard=_make_clipboard(),
        full_screen=False,
        mouse_support=True,
    )
    application = app

    try:
        return app.run()
    except (EOFError, KeyboardInterrupt):
        return None
    except Exception:
        return None


def _getpass_fallback(prompt: str) -> str:
    """Fallback for environments where getpass.getpass cannot disable echo back (e.g. isatty=False)."""
    if os.name == "nt":
        import msvcrt

        # To ensure synchronization with the status display (stderr), the prompt also prioritizes stderr.
        # This prevents missing displays due to stdout buffering or order inconsistency.
        out = None
        try:
            if sys.stderr.isatty():
                out = sys.stderr
            elif sys.stdout.isatty():
                out = sys.stdout
            else:
                out = open("CON", "w", encoding="utf-8", errors="replace")
        except Exception:
            out = sys.stderr

        try:
            if out:
                out.write(prompt)
                out.flush()
            else:
                print(prompt, end="", flush=True)

            # Flushing look-ahead input would erase input entered just before the prompt appears,
            # making it feel like key inputs are not accepted. Do not flush here.
            pass

            pw = []
            while True:
                # Use getwch() to retrieve Unicode characters directly (no echo)
                char = msvcrt.getwch()
                if char in ("\r", "\n"):
                    if out:
                        out.write("\n")
                        out.flush()
                    return "".join(pw)
                if char == "\x03":  # Ctrl+C
                    raise KeyboardInterrupt
                if char == "\x08":  # Backspace
                    if pw:
                        pw.pop()
                elif char == "\x00" or char == "\xe0":
                    # Skip the leading byte of special keys (arrow keys, etc.)
                    msvcrt.getwch()
                else:
                    pw.append(char)
        except Exception:
            # Final fallback
            if out:
                out.write("\n[WARN] " + _("getch() fallback to input()") + "\n")
                out.flush()
            print(prompt, end="", flush=True)
            return input()
    else:
        print(prompt, end="", flush=True)
        return getpass.getpass("")
