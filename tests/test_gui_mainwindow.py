"""Main window behaviour with real Qt widgets.

Skipped without PySide6; the macOS platform job installs it and runs this file.
"""

from __future__ import annotations

import io
import os
import queue
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from uagent import core  # noqa: E402
from uagent.scheckgui_impl import mainwindow, state, theme  # noqa: E402
from uagent.scheckgui_impl.config import GuiConfig  # noqa: E402
from uagent.utils.input_history import load_input_history  # noqa: E402


class _IdleWorker(QtCore.QObject):
    sig_finished = QtCore.Signal()
    sig_history_bootstrap = QtCore.Signal(list)
    sig_image_event = QtCore.Signal(dict)
    sig_job_notice = QtCore.Signal(dict)
    sig_job_confirmation_request = QtCore.Signal(object)
    sig_job_confirmation_cancel = QtCore.Signal(str)
    sig_inception_diffusion = QtCore.Signal(object)

    def __init__(self, _cfg):
        super().__init__()

    def run(self):
        pass

    def stop(self):
        pass


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_HISTORY_FILE", str(tmp_path / "history"))
    monkeypatch.setattr(mainwindow, "ScheckWorker", _IdleWorker)
    monkeypatch.setattr(mainwindow, "forward_to_mesh", lambda _text: None)
    monkeypatch.setattr(mainwindow, "stop_background_scheduler", lambda: [])
    monkeypatch.setattr(state, "_log_buffer", io.StringIO())
    monkeypatch.setattr(core, "event_queue", queue.Queue())
    monkeypatch.setattr(core, "human_ask_active", False)
    monkeypatch.setattr(core, "human_ask_is_password", False)
    win = mainwindow.MainWindow(GuiConfig("", "", None))
    win._monitor_timer.stop()
    win.show()
    app.processEvents()
    yield win
    win.close()


def _log(app, window, text: str) -> None:
    state._log_buffer.seek(0, io.SEEK_END)
    state._log_buffer.write(text)
    window._update_ui_from_log()
    app.processEvents()


def _distance_from_bottom(window) -> int:
    bar = window._output.verticalScrollBar()
    return bar.maximum() - bar.value()


def test_lines_that_mention_multiline_are_shown(app, window) -> None:
    _log(app, window, "Use a Multiline string here\n[STATE] BUSY\n")
    text = window._output.toPlainText()
    assert "Use a Multiline string here" in text
    assert "[STATE]" not in text


def test_output_follows_until_the_reader_scrolls_up(app, window) -> None:
    _log(app, window, "line\n" * 300)
    bar = window._output.verticalScrollBar()
    assert bar.maximum() > 0
    assert _distance_from_bottom(window) == 0

    window.resize(700, 500)
    app.processEvents()
    _log(app, window, "after resize\n" * 20)
    assert _distance_from_bottom(window) == 0

    bar.triggerAction(QtWidgets.QAbstractSlider.SliderPageStepSub)
    bar.triggerAction(QtWidgets.QAbstractSlider.SliderPageStepSub)
    position = bar.value()
    _log(app, window, "more\n" * 50)
    assert bar.value() == position

    bar.setValue(bar.maximum())
    _log(app, window, "more\n" * 50)
    assert _distance_from_bottom(window) == 0


def test_new_output_keeps_the_selection(app, window) -> None:
    _log(app, window, "select me\n")
    assert window._output.find("select me", QtGui.QTextDocument.FindBackward)
    _log(app, window, "next line\n")
    assert window._output.textCursor().selectedText() == "select me"


def test_answering_a_question_keeps_the_attachments(
    app, window, monkeypatch, tmp_path
) -> None:
    attachment = tmp_path / "note.txt"
    attachment.write_text("x", encoding="utf-8")
    window._on_files_dropped([str(attachment)])
    # Items are added to the strip by a delayed timer.
    deadline = time.monotonic() + 10
    while window._thumbs.count() == 0 and time.monotonic() < deadline:
        app.processEvents(QtCore.QEventLoop.AllEvents, 50)
        time.sleep(0.01)
    answers: queue.Queue = queue.Queue()
    monkeypatch.setattr(core, "human_ask_active", True)
    monkeypatch.setattr(core, "human_ask_queue", answers)

    window._on_send()
    assert answers.empty()  # attachments alone are not an answer

    window._input.setPlainText("yes")
    window._on_send()
    assert answers.get_nowait() == "yes"
    assert window._attached_files == [str(attachment)]
    assert window._thumbs.count() == 1

    monkeypatch.setattr(core, "human_ask_active", False)
    window._input.setPlainText("here it is")
    window._on_send()
    event = core.event_queue.get_nowait()
    assert event["files"] == [str(attachment)]
    assert window._attached_files == []
    assert window._thumbs.count() == 0


def test_multiline_prompts_are_kept_in_the_history(app, window) -> None:
    window._input.setPlainText("line 1\nline 2")
    window._on_send()
    assert load_input_history() == ["line 1\nline 2"]

    window._history.clear()
    window._load_history_from_file()
    window._on_history_bootstrap(["line 1\nline 2", "new"])
    assert [entry.text for entry in window._history] == ["line 1\nline 2", "new"]


def test_paste_shortcut_is_not_taken(app, window) -> None:
    keys = {shortcut.key() for shortcut in window.findChildren(QtGui.QShortcut)}
    assert QtGui.QKeySequence("Ctrl+Return") in keys
    assert QtGui.QKeySequence("Ctrl+V") not in keys


def test_stylesheet_is_used_for_ordinary_light_palettes(app, monkeypatch) -> None:
    # Fails if this Qt lacks the API that _is_high_contrast() relies on.
    style_hints = QtGui.QGuiApplication.styleHints()
    preference = style_hints.accessibility().contrastPreference()
    assert isinstance(preference, QtCore.Qt.ContrastPreference)

    original = app.palette()
    monkeypatch.setattr(theme, "_is_high_contrast", lambda: False)
    try:
        for window_color, text_color, expected in (
            ("#f0f0f0", "#000000", True),
            ("#202020", "#ffffff", False),
        ):
            palette = QtGui.QPalette(QtGui.QColor(window_color))
            palette.setColor(QtGui.QPalette.WindowText, QtGui.QColor(text_color))
            app.setPalette(palette)
            assert theme.should_use_stylesheet() is expected
    finally:
        app.setPalette(original)

    monkeypatch.setattr(theme, "_is_high_contrast", lambda: True)
    assert not theme.should_use_stylesheet()
