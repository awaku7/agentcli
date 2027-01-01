"""Main window behaviour with real Qt widgets.

Skipped without PySide6; the macOS platform job installs it and runs this file.
"""

from __future__ import annotations

import json
import os
import queue
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from uagent import core  # noqa: E402
from uagent.scheckgui_impl import (  # noqa: E402
    font_loader,
    leave_turn,
    mainwindow,
    pending_messages,
    state,
    theme,
)
from uagent.runtime.session_store import SessionStore  # noqa: E402
from uagent.scheckgui_impl.colors import DARK, LIGHT  # noqa: E402
from uagent.scheckgui_impl.config import GuiConfig  # noqa: E402
from uagent.scheckgui_impl.log_buffer import LogBuffer  # noqa: E402
from uagent.tools.pdf_export_html import markdown_renderer  # noqa: E402
from uagent.utils.input_history import load_input_history  # noqa: E402


class _IdleWorker(QtCore.QObject):
    sig_finished = QtCore.Signal()
    sig_history_bootstrap = QtCore.Signal(list)
    sig_image_event = QtCore.Signal(dict)
    sig_job_notice = QtCore.Signal(dict)
    sig_job_confirmation_request = QtCore.Signal(object)
    sig_job_confirmation_cancel = QtCore.Signal(str)
    sig_inception_diffusion = QtCore.Signal(object)
    sig_token_usage = QtCore.Signal(str, str)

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
    monkeypatch.setattr(state, "_log_buffer", LogBuffer())
    monkeypatch.setattr(core, "event_queue", queue.Queue())
    monkeypatch.setattr(pending_messages, "PENDING", pending_messages.PendingMessages())
    monkeypatch.setattr(core, "human_ask_active", False)
    monkeypatch.setattr(core, "human_ask_is_password", False)
    win = mainwindow.MainWindow(GuiConfig("", "", None))
    win._monitor_timer.stop()
    win.show()
    app.processEvents()
    yield win
    win.close()


@pytest.fixture
def markdown(window):
    renderer = markdown_renderer()
    assert renderer is not None
    window._conversation._render = renderer


def _log(app, window, text: str, kind: str = "output") -> None:
    state._log_buffer.write_kind(text, kind)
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


@pytest.fixture
def themed(app, monkeypatch, tmp_path):
    """Allow theme changes, and undo them afterwards."""
    monkeypatch.setattr(theme, "_is_high_contrast", lambda: False)
    monkeypatch.setattr(theme, "_current", LIGHT)
    monkeypatch.setattr(state, "_THEME_MODE", "light")
    config_file = tmp_path / "gui.json"
    monkeypatch.setattr(state, "_FONT_SIZE_CONFIG_FILE", str(config_file))
    yield config_file
    QtGui.QGuiApplication.styleHints().unsetColorScheme()
    app.setPalette(QtGui.QPalette())
    app.setStyleSheet("")


def test_theme_modes(app, themed, monkeypatch) -> None:
    # Fails if this Qt lacks the API that _is_high_contrast() relies on.
    style_hints = QtGui.QGuiApplication.styleHints()
    preference = style_hints.accessibility().contrastPreference()
    assert isinstance(preference, QtCore.Qt.ContrastPreference)

    for mode, dark in (("dark", True), ("light", False)):
        assert theme.apply_theme(app, mode).dark is dark
        base = app.palette().color(QtGui.QPalette.Base)
        assert base.name() == theme.current().surface
        assert theme.current().window in app.styleSheet()
    for system in (True, False):
        monkeypatch.setattr(theme, "system_is_dark", lambda: system)
        assert theme.apply_theme(app, "system").dark is system

    monkeypatch.setattr(theme, "_is_high_contrast", lambda: True)
    theme.apply_theme(app, "dark")
    assert app.styleSheet() == ""


def _colour_of(window, text: str) -> str:
    cursor = window._output.document().find(text)
    assert not cursor.isNull()
    return cursor.charFormat().foreground().color().name()


def test_theme_change_recolours_what_is_shown(app, themed, window, markdown) -> None:
    _log(app, window, "[INFO] ready\n")
    _log(app, window, "a question\n", "user")
    _log(app, window, "[TOOL] read_file a\n", "tool")
    _log(app, window, "## Heading\n\nsome words\n", "answer")
    window._conversation.finish()
    before = window._output.toPlainText()

    window._choose_theme("dark")
    assert json.loads(themed.read_text(encoding="utf-8"))["theme"] == "dark"
    assert window._output.toPlainText() == before
    assert _colour_of(window, "[INFO] ready") == DARK.log("#2f6f73")
    assert _colour_of(window, "some words") == DARK.text
    assert _colour_of(window, "a question") == DARK.text

    (block_id,) = window._conversation._folds
    window._handle_output_anchor(QtCore.QUrl(f"uag-fold:{block_id}"))
    window._handle_output_anchor(QtCore.QUrl(f"uag-fold:{block_id}"))
    window._choose_theme("light")
    assert window._output.toPlainText() == before
    assert _colour_of(window, "[INFO] ready") == "#2f6f73"
    assert _colour_of(window, "some words") == LIGHT.text


def test_system_theme_changes_only_matter_when_followed(
    app, themed, window, monkeypatch
) -> None:
    for name in (theme, mainwindow):
        monkeypatch.setattr(name, "system_is_dark", lambda: True)
    window._on_system_theme_changed()
    assert not theme.current().dark
    window._choose_theme("system")
    assert theme.current().dark


@pytest.fixture
def sessions(monkeypatch, tmp_path):
    """Two stored sessions in the current folder; the first one is active."""
    monkeypatch.chdir(tmp_path)
    store = SessionStore(tmp_path / "sessions.sqlite3")
    ids = []
    for name in ("current", "older"):
        session = store.create_session(
            project="demo", entry_point="gui", project_path=str(tmp_path)
        )
        store.append_message(session.session_id, "user", f"{name} question")
        store.append_message(session.session_id, "assistant", f"{name} answer")
        ids.append(session.session_id)
    monkeypatch.setattr(core, "session_store", store, raising=False)
    monkeypatch.setattr(core, "session_id", ids[0], raising=False)
    monkeypatch.setattr(core, "status_busy", False)
    yield store, ids
    store.close()


def _select(window, session_id: str) -> None:
    rows = window._sidebar.list
    for index in range(rows.count()):
        if rows.item(index).data(QtCore.Qt.UserRole) == session_id:
            rows.setCurrentRow(index)
            return
    raise AssertionError("session is not listed")


def test_selected_session_is_readable_in_high_contrast(
    app, themed, sessions, window, monkeypatch
) -> None:
    _store, (current, _older) = sessions
    monkeypatch.setattr(theme, "_is_high_contrast", lambda: True)
    theme.apply_theme(app, "dark")
    window._update_ui_from_log()
    rows = window._sidebar.list
    palette = rows.palette()
    highlight = QtGui.QColor("#8ee3f0")
    palette.setColor(QtGui.QPalette.Text, QtGui.QColor("#ffffff"))
    palette.setColor(QtGui.QPalette.Highlight, highlight)
    palette.setColor(QtGui.QPalette.HighlightedText, QtGui.QColor("#000000"))
    rows.setPalette(palette)
    _select(window, current)

    size = QtCore.QSize(300, 60)
    selected = QtWidgets.QStyle.State_Enabled | QtWidgets.QStyle.State_Selected

    def paint(state) -> QtGui.QImage:
        image = QtGui.QImage(size, QtGui.QImage.Format_RGB32)
        image.fill(QtGui.QColor("#000000"))
        option = QtWidgets.QStyleOptionViewItem()
        option.initFrom(rows)
        option.widget = rows
        option.rect = QtCore.QRect(QtCore.QPoint(0, 0), size)
        option.state = state
        painter = QtGui.QPainter(image)
        rows.itemDelegate().paint(painter, option, rows.currentIndex())
        painter.end()
        return image

    image = paint(selected)
    assert paint(selected | QtWidgets.QStyle.State_HasFocus) != image
    lightness = [
        image.pixelColor(x, y).lightness()
        for x in range(size.width())
        for y in range(size.height())
    ]
    assert image.pixelColor(1, 1) == highlight
    assert max(lightness) <= highlight.lightness()  # no light text
    assert min(lightness) < 80  # but dark text


def test_sidebar_resumes_another_session(app, sessions, window, monkeypatch) -> None:
    _store, (current, older) = sessions
    window._update_ui_from_log()
    sidebar = window._sidebar

    _select(window, current)
    assert not sidebar.resume_action.isEnabled()
    assert not sidebar.delete_action.isEnabled()
    assert sidebar.export_action.isEnabled()

    _select(window, older)
    sidebar.resume_action.trigger()
    event = core.event_queue.get_nowait()
    assert event == {"kind": "command", "text": f":sessions load {older}"}
    assert "older answer" not in window._output.toPlainText()

    monkeypatch.setattr(core, "session_id", older)  # as the worker does
    window._update_ui_from_log()
    assert "older answer" in window._output.toPlainText()
    _select(window, older)
    assert not sidebar.resume_action.isEnabled()


def test_resuming_while_asked_cancels_the_question(
    app, sessions, window, monkeypatch
) -> None:
    _store, (_current, older) = sessions
    window._update_ui_from_log()
    answers: queue.Queue = queue.Queue()
    monkeypatch.setattr(core, "human_ask_active", True)
    monkeypatch.setattr(core, "human_ask_queue", answers)
    monkeypatch.setattr(core, "interrupt_requested", False)

    _select(window, older)
    window._sidebar.resume_action.trigger()
    event = core.event_queue.get_nowait()
    assert event == {"kind": "command", "text": f":sessions load {older}"}
    assert answers.get_nowait() == "cancel"
    assert core.interrupt_requested
    leave_turn.turn_left(core)  # as the worker does
    assert not core.interrupt_requested


def test_sidebar_search_and_delete(app, sessions, window, monkeypatch) -> None:
    store, (_current, older) = sessions
    window._update_ui_from_log()
    window._sidebar.search.setText("older")
    window._sidebar.refresh()
    assert window._sidebar.list.count() == 1

    answers = iter([QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.Yes])
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *_args: next(answers))
    for remaining in (2, 1):
        _select(window, older)
        window._sidebar.delete_action.trigger()
        assert len(store.list_sessions()) == remaining
    assert window._sidebar.list.count() == 0


def test_pdf_export_runs_off_the_ui_thread(
    app, sessions, window, monkeypatch, tmp_path
) -> None:
    import threading

    _store, (current, _older) = sessions
    calls = []

    def export(_store, session_id, path, **options):
        calls.append((session_id, path, options, threading.current_thread()))
        return json.dumps({"ok": True, "msg": "done", "d": {"saved_files": [path]}})

    monkeypatch.setattr(mainwindow, "export_session_pdf", export)
    options = mainwindow.PdfOptionsDialog(window)
    assert options.options() == {"max_messages": 500, "full": False}
    options.all.setChecked(True)
    options.full.setChecked(True)

    window._start_pdf_export(current, str(tmp_path / "a.pdf"), options.options())
    deadline = time.monotonic() + 10
    while window._pdf_running and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert not window._pdf_running
    session_id, _path, used, thread = calls[0]
    assert (session_id, used) == (current, {"max_messages": 0, "full": True})
    assert thread is not threading.main_thread()
    for box in window.findChildren(QtWidgets.QMessageBox):
        assert box.text() == "done"
        box.close()


def test_command_and_auto_pilot_dialogs(app, window) -> None:
    commands = mainwindow.CommandDialog(window)
    commands.search.setText(":tokens")
    assert commands.command() == ":tokens "

    auto = mainwindow.AutoPilotDialog(window)
    assert auto.command() == ""
    auto.goal.setPlainText("tidy\nup")
    assert auto.command() == ":auto tidy up --max-rounds 10"


def _button(window, text):
    return next(
        button
        for button in window._sidebar.findChildren(QtWidgets.QPushButton)
        if button.text() == text
    )


@pytest.mark.parametrize(
    ("asking", "notice"),
    [
        (False, ":profile runs as soon as the agent is free."),
        (True, ":profile runs after you have answered the question."),
    ],
)
def test_a_command_that_has_to_wait_says_so(
    app, window, monkeypatch, asking, notice
) -> None:
    monkeypatch.setattr(core, "status_busy", not asking)
    monkeypatch.setattr(core, "human_ask_active", asking)
    _button(window, "Profile").click()

    event = core.event_queue.get_nowait()
    assert event == {"kind": "command", "text": ":profile", "echo": True}
    assert window.statusBar().currentMessage() == notice
    window._update_ui_from_log()
    assert window.statusBar().currentMessage() == notice

    event["started"] = True  # as the worker does
    window._update_ui_from_log()
    assert window.statusBar().currentMessage() == ""


def test_a_command_that_runs_at_once_shows_no_notice(app, window, monkeypatch) -> None:
    monkeypatch.setattr(core, "status_busy", False)
    _button(window, "Memory").click()
    event = core.event_queue.get_nowait()
    assert window.statusBar().currentMessage() == ""

    # Still not taken after a moment, as during the startup.
    window._show_command_waits(event)
    assert "as soon as the agent is free" in window.statusBar().currentMessage()


def test_after_a_failed_start_nothing_is_queued_in_silence(
    app, window, monkeypatch
) -> None:
    monkeypatch.setattr("sys.stdout", mainwindow_redirect())
    window._worker.sig_finished.emit()
    app.processEvents()

    _button(window, "Profile").click()
    window._input.setPlainText("hello")
    window._on_send()
    window._update_ui_from_log()

    assert core.event_queue.empty()
    shown = window._output.toPlainText()
    assert shown.count("The agent is not running") == 2


def test_status_and_attachment_strip(app, window, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(core, "status_busy", True)
    monkeypatch.setattr(core, "status_label", "LLM")
    window._update_ui_from_log()
    assert window._status_label.text() == "LLM"
    assert window._status_label.property("busy") is True

    assert not window._thumbs.isVisible()
    window._thumbs.addItem("note.txt")
    assert window._thumbs.isVisible()
    window._thumbs.clear()
    assert not window._thumbs.isVisible()


def test_prose_uses_the_text_font_and_logs_do_not(app, window) -> None:
    _log(app, window, "Hello\n[INFO] log\n")
    for text, prose in (("Hello", True), ("[INFO] log", False)):
        cursor = window._output.document().find(text)
        families = cursor.charFormat().fontFamilies()
        assert ((families[0] == "Noto Sans")) is prose


@pytest.mark.parametrize("policy", ["off", "prompt", "allow"])
def test_font_download_follows_the_install_policy(
    app, window, monkeypatch, tmp_path, policy
) -> None:
    monkeypatch.setenv("UAGENT_AUTO_INSTALL", policy)
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path / "state"))
    fonts = font_loader.missing_fonts("ja", set())
    requested = []
    applied = []

    def download(font):
        requested.append(font.family)
        if font.family == "Noto Color Emoji":
            raise OSError("offline")
        return tmp_path / "missing.ttf"

    questions = []
    monkeypatch.setattr(font_loader, "download_font", download)
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args: questions.append(args) or QtWidgets.QMessageBox.No,
    )
    downloader = font_loader.FontDownloader(window, lambda: applied.append(True))
    downloader.start(fonts)
    deadline = time.monotonic() + (10 if policy == "allow" else 0.3)
    while not applied and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)

    assert bool(questions) is (policy == "prompt")
    assert bool(requested) is (policy == "allow")
    assert bool(applied) is (policy == "allow")


def test_new_session_button(app, sessions, window, monkeypatch) -> None:
    store, _ids = sessions
    window._update_ui_from_log()
    _log(app, window, "old output\n")
    window._sidebar.new_button.click()
    assert core.event_queue.get_nowait()["text"] == ":sessions new"
    assert "old output" in window._output.toPlainText()

    # Output written between two refreshes: the old session's end, then the new
    # session's first answer, already stored by the time the window looks.
    state._log_buffer.write("last old line\n")
    fresh = store.create_session(project="demo", entry_point="gui")
    monkeypatch.setattr(core, "session_id", fresh.session_id)
    state.mark_new_session_output()
    store.append_message(fresh.session_id, "user", "first question")
    _log(app, window, "first answer\n")
    text = window._output.toPlainText()
    assert "old" not in text
    assert "New session" in text and "first answer" in text

    _log(app, window, "second answer\n")
    assert "first answer" in window._output.toPlainText()


def test_new_session_shortcut(app, window) -> None:
    shortcut = window._sidebar.new_button.shortcut()
    assert shortcut == QtGui.QKeySequence(QtGui.QKeySequence.New)


def _has_table(window) -> bool:
    return bool(window._output.document().rootFrame().childFrames())


def test_answer_is_formatted_once_it_is_complete(app, window, markdown) -> None:
    _log(app, window, "before\n")
    _log(app, window, "| a | b |\n|---|", "answer")
    _log(app, window, "---|\n| 1 | **2** |\n", "answer")
    assert "| 1 | **2** |" in window._output.toPlainText()

    window._update_ui_from_log()  # nothing new and idle: the answer is complete
    text = window._output.toPlainText()
    assert _has_table(window)
    assert "**" not in text and "|---" not in text
    assert "before" in text and "2" in text

    _log(app, window, "after\n")
    assert window._output.toPlainText().rstrip().endswith("after")


def test_status_lines_do_not_split_an_answer(app, window, markdown) -> None:
    _log(app, window, "**bo", "answer")
    _log(app, window, "\n[STATE] BUSY [LLM]\n")
    _log(app, window, "ld** end", "answer")
    window._conversation.finish()
    assert "bold end" in window._output.toPlainText()


def test_answer_stays_readable_without_the_renderer(app, window) -> None:
    window._conversation._render = None
    _log(app, window, "**bold**\n", "answer")
    window._conversation.finish()
    window._conversation.add_answer("**again**")
    text = window._output.toPlainText()
    assert text.count("**bold**") == 1 and "**again**" in text


def test_folds_open_and_close_in_place(app, window, markdown) -> None:
    _log(app, window, "first question\n", "user")
    _log(app, window, "[TOOL] read_file a\n  \u2514 10 lines\n", "tool")
    _log(app, window, "[TOOL] read_file b\n  \u2514 20 lines\n", "tool")
    _log(app, window, "the answer\n", "answer")
    _log(app, window, "second question\n", "user")
    closed = window._output.toPlainText()
    assert "read_file b (+1)" in closed
    assert "10 lines" not in closed

    (block_id,) = window._conversation._folds
    link = QtCore.QUrl(f"uag-fold:{block_id}")
    window._handle_output_anchor(link)
    opened = window._output.toPlainText()
    order = ["first question", "10 lines", "20 lines", "the answer", "second question"]
    positions = [opened.index(part) for part in order]
    assert positions == sorted(positions)

    window._handle_output_anchor(link)
    assert window._output.toPlainText() == closed
    for _ in range(4):
        window._handle_output_anchor(link)
    assert window._output.toPlainText() == closed


def test_fold_names_the_call_and_not_its_diff(app, window, markdown) -> None:
    _log(app, window, "[TOOL] edit_file a.py\n", "tool")
    _log(app, window, "- old\n", "tool_diff_del")
    _log(app, window, "+ new\n", "tool_diff_add")
    _log(app, window, "  \u2514 done\n", "tool_success")
    text = window._output.toPlainText()
    assert "[TOOL] edit_file a.py" in text
    assert "+ new" not in text and "a.py (+" not in text
    (block_id,) = window._conversation._folds
    window._handle_output_anchor(QtCore.QUrl(f"uag-fold:{block_id}"))
    assert "- old\n+ new\n" in window._output.toPlainText()


def test_sent_message_is_shown_as_text(app, window, monkeypatch) -> None:
    monkeypatch.setattr("sys.stdout", mainwindow_redirect())
    window._input.setPlainText("<b>hi</b>\nthere")
    window._on_send()
    window._update_ui_from_log()
    assert "<b>hi</b>" in window._output.toPlainText()


def test_a_message_during_a_response_waits_in_a_bar(app, window, monkeypatch) -> None:
    monkeypatch.setattr("sys.stdout", mainwindow_redirect())
    monkeypatch.setattr(core, "status_busy", True)
    monkeypatch.setattr(core, "interrupt_requested", False)
    inbox = pending_messages.PENDING.inbox
    with inbox.turn(lambda text, _messages: {"role": "user", "content": text}):
        window._input.setPlainText("write tests too")
        window._on_send()
        window._update_ui_from_log()
        assert window._pending_bar.isVisible()
        assert window._pending_label.text() == (
            "Joins this response at its next step: write tests too"
        )
        assert "write tests too" not in window._output.toPlainText()

        window._input.setPlainText("more")
        window._take_back_btn.click()
        assert window._input.toPlainText() == "write tests too\nmore"
        assert not window._pending_bar.isVisible()

        window._on_send()
        assert [item.text for item in inbox.take()] == ["write tests too\nmore"]
        window._update_ui_from_log()
        assert not window._pending_bar.isVisible()
        assert "write tests too" in window._output.toPlainText()

        window._input.setPlainText("later")
        window._on_send()
        assert window._next_turn_btn.isVisible()
        window._next_turn_btn.click()
        assert window._pending_label.text() == "Sent after this response: later"
        assert not window._next_turn_btn.isVisible()
        window._send_now_btn.click()
        assert core.interrupt_requested


def mainwindow_redirect():
    from uagent.scheckgui_impl.widgets import RedirectToLog

    return RedirectToLog(state._log_buffer, None)


def test_token_counts_fit_the_status_bar(app, window) -> None:
    full = "ctx 48,210/200k (24%) | Session: in 120,430 / cached 98,000 / out 3,400"
    narrow = "ctx 48,210/200k (24%)"
    label = window._usage_label
    assert window.statusBar().currentMessage() == ""
    minimum = window.minimumSizeHint().width()
    window._worker.sig_token_usage.emit(full, narrow)
    app.processEvents()
    assert window.minimumSizeHint().width() == minimum
    window.resize(1900, 700)
    app.processEvents()
    assert label.text() == full
    window.resize(window.minimumSizeHint())
    app.processEvents()
    assert label.text() == narrow
    assert label.toolTip() == full
    window._worker.sig_token_usage.emit("", "")
    app.processEvents()
    assert label.text() == ""

    window._apply_font_size(state._FONT_SIZE_LEVEL)
    assert label.isHidden()  # the message has the place for a moment
    window.statusBar().clearMessage()
    assert not label.isHidden()
