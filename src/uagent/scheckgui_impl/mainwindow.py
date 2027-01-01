"""Main window for the uagent GUI (split from scheckgui.py)."""

from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import sys
import threading
import uuid
from pathlib import Path
from collections.abc import Callable
from typing import Any, Optional
from urllib.parse import unquote
from urllib.request import Request, urlopen

from PySide6 import QtCore, QtGui, QtMultimedia, QtWidgets

from ..i18n import _
from .. import core
from ..utils.input_history import append_input_history, load_input_history
from ..utils.paths import get_state_dir
from ..util_tools import (
    apply_reasoning_arg,
    apply_verbosity_arg,
    get_display_reasoning,
    get_reasoning_mode,
    get_verbosity_mode,
    image_file_to_data_url,
)
from ..tools.pybitchat_shared import forward_to_mesh
from ..attachment_utils import materialize_attachment
from ..scheduler import stop_background_scheduler
from ..runtime.round_outcome import project_round_outcome, round_outcome_key
from ..runtime.sandbox_config import sandbox_startup_label
from ..runtime.state_labels import state_label
from ..util_pdf_export import export_session_pdf
from ..welcome import get_welcome_message
from . import pending_messages, state
from .config import (
    GuiConfig,
    HistoryEntry,
    _save_font_size_config,
    _save_theme_config,
)
from .conversation_view import ConversationView
from .icons import (
    _make_close_icon,
    _make_detail_icon,
    _make_font_icon,
    _make_help_icon,
    _make_reasoning_icon,
    _make_stop_icon,
)
from .leave_turn import keep_leaving, leave_turn_if_asking
from .line_style import LineStyler
from .log_buffer import read_segments
from .output_scroll import ScrollFollower
from .pending_messages import echo_user
from .session_data import pdf_file_name, recent_conversation
from .sidebar import AutoPilotDialog, CommandDialog, PdfOptionsDialog, Sidebar
from .theme import apply_theme, system_is_dark, text_families, text_font
from .theme import current as current_theme
from .widgets import (
    DropInput,
    DropOutput,
    DropThumbs,
    UsageLabel,
    _gui_norm_path,
)
from .worker import ScheckWorker

THUMB_SIZE_PX = 96
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
AUDIO_EXTS = {
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".opus",
    ".wma",
    ".mp4",
    ".webm",
}


class MainWindow(QtWidgets.QMainWindow):
    _sig_pdf_finished = QtCore.Signal(str)

    _output: QtWidgets.QTextBrowser
    _input: QtWidgets.QPlainTextEdit
    _pw_input: QtWidgets.QLineEdit
    _status_label: QtWidgets.QLabel
    _sandbox_label: QtWidgets.QLabel
    _workdir_label: QtWidgets.QLabel
    _provider_model_label: QtWidgets.QLabel
    _mode_label: QtWidgets.QLabel
    _URL_RE = re.compile(r"\b(https?://[^\s<>\"']+|www\.[^\s<>\"']+)", re.IGNORECASE)
    _FONT_SIZE_ACTIONS: dict[int, QtGui.QAction] = {}

    @staticmethod
    def _escape_html(text: str) -> str:
        return (
            (text or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;")
        )

    @classmethod
    def _linkify_html(cls, text: str) -> str:
        escaped = cls._escape_html(text or "")

        def _repl(m: re.Match) -> str:
            raw = m.group(0)
            href = raw
            if raw.lower().startswith("www."):
                href = "https://" + raw
            return f'<a href="{href}" style="color:#2f6f73; text-decoration: underline;">{raw}</a>'

        linked = cls._URL_RE.sub(_repl, escaped)
        return linked.replace("\n", "<br>")

    @staticmethod
    def _ansi_color(code: int, *, background: bool = False) -> Optional[str]:
        fg = {
            30: "#000000",
            31: "#dc2626",
            32: "#16a34a",
            33: "#ca8a04",
            34: "#2f6f73",
            35: "#a855f7",
            36: "#0891b2",
            37: "#d1d5db",
            90: "#6b7280",
            91: "#f87171",
            92: "#4ade80",
            93: "#facc15",
            94: "#60a5fa",
            95: "#d8b4fe",
            96: "#22d3ee",
            97: "#ffffff",
        }
        bg = {
            40: "#000000",
            41: "#dc2626",
            42: "#16a34a",
            43: "#ca8a04",
            44: "#2f6f73",
            45: "#a855f7",
            46: "#0891b2",
            47: "#d1d5db",
            100: "#6b7280",
            101: "#f87171",
            102: "#4ade80",
            103: "#facc15",
            104: "#60a5fa",
            105: "#d8b4fe",
            106: "#22d3ee",
            107: "#ffffff",
        }
        return (bg if background else fg).get(code)

    @staticmethod
    def _ansi_256_color(n: int) -> str:
        n = max(0, min(255, int(n)))
        base = [
            "#000000",
            "#800000",
            "#008000",
            "#808000",
            "#000080",
            "#800080",
            "#008080",
            "#c0c0c0",
            "#808080",
            "#ff0000",
            "#00ff00",
            "#ffff00",
            "#0000ff",
            "#ff00ff",
            "#00ffff",
            "#ffffff",
        ]
        if n < 16:
            return base[n]
        if n < 232:
            n -= 16
            r = n // 36
            g = (n % 36) // 6
            b = n % 6

            def _c(v: int) -> int:
                return 0 if v == 0 else 55 + 40 * v

            return f"#{_c(r):02x}{_c(g):02x}{_c(b):02x}"
        v = 8 + (n - 232) * 10
        return f"#{v:02x}{v:02x}{v:02x}"

    @QtCore.Slot(object)
    def _on_inception_diffusion(self, text: object) -> None:
        """Replace the active GUI diffusion snapshot in-place."""
        if text is None:
            self._inception_diffusion_anchor = None
            return
        try:
            cursor = QtGui.QTextCursor(self._output.document())
            anchor = getattr(self, "_inception_diffusion_anchor", None)
            if anchor is None:
                cursor.movePosition(QtGui.QTextCursor.End)
                anchor = cursor.position()
            cursor.setPosition(int(anchor))
            cursor.movePosition(QtGui.QTextCursor.End, QtGui.QTextCursor.KeepAnchor)
            cursor.insertText(str(text))
            self._inception_diffusion_anchor = cursor.position()
        except Exception:
            pass

    def _output_end_cursor(self) -> QtGui.QTextCursor:
        """Return a cursor for appending that leaves view and selection alone."""
        cursor = QtGui.QTextCursor(self._output.document())
        cursor.movePosition(QtGui.QTextCursor.End)
        return cursor

    def _on_output_scrolled(self, value: int) -> None:
        self._scroll_follower.on_value_changed(
            value, self._output.verticalScrollBar().maximum()
        )

    def _on_output_range_changed(self, _minimum: int, maximum: int) -> None:
        if self._scroll_follower.following:
            self._output.verticalScrollBar().setValue(maximum)

    def _scroll_output_to_end(self) -> None:
        self._scroll_follower.following = True
        bar = self._output.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _reset_line_style(self) -> None:
        self._line_styler = LineStyler()

    def _visible_output(self, text: str) -> str:
        """Drop status lines, which the header shows, from captured output."""
        lines = []
        for line in text.splitlines(keepends=True):
            plain = self._ansi_re.sub("", line)
            if plain.strip().startswith("[STATE]"):
                continue
            # Status updates can also land in the middle of streamed text.
            if "[STATE]" in plain:
                line = re.sub(r"\[STATE\]\s+\w+(?:\s+\[[^\]]*\])?", "", plain)
                if not line.strip():
                    continue
            lines.append(line)
        return "".join(lines)

    def _append_ansi_text(self, text: str) -> None:
        """Append ANSI-colored text without using HTML. SGR underline is ignored."""
        text = text or ""
        cursor = self._output_end_cursor()
        colors = current_theme()

        state: dict[str, Any] = {"fg": None, "bg": None, "bold": False, "italic": False}

        def _format() -> QtGui.QTextCharFormat:
            fmt = QtGui.QTextCharFormat()
            # Reset rich-text/link state that may remain after insertHtml() blocks.
            # This prevents normal log text from inheriting anchor underline/href.
            fmt.setAnchor(False)
            fmt.setAnchorHref("")
            fmt.setFontUnderline(False)
            if state.get("fg"):
                fmt.setForeground(QtGui.QBrush(QtGui.QColor(str(state["fg"]))))
            if state.get("bg"):
                fmt.setBackground(QtGui.QBrush(QtGui.QColor(str(state["bg"]))))
            if state.get("bold"):
                fmt.setFontWeight(QtGui.QFont.Bold)
            else:
                fmt.setFontWeight(QtGui.QFont.Normal)
            fmt.setFontItalic(bool(state.get("italic")))
            return fmt

        def _plain_line_format(line: str) -> QtGui.QTextCharFormat:
            fmt = QtGui.QTextCharFormat()
            fmt.setAnchor(False)
            fmt.setAnchorHref("")
            fmt.setFontUnderline(False)
            fmt.setFontWeight(QtGui.QFont.Normal)
            s = (line or "").lstrip()
            if s.startswith(("[ERROR]", "[FATAL]")):
                fmt.setForeground(QtGui.QColor(colors.log("#dc2626")))
                fmt.setFontWeight(QtGui.QFont.Bold)
            elif s.startswith(("[WARN]", "[TOOL]")):
                fmt.setForeground(QtGui.QColor(colors.log("#ca8a04")))
                fmt.setFontWeight(QtGui.QFont.Bold)
            elif s.startswith("[url]"):
                fmt.setForeground(QtGui.QColor(colors.log("#0891b2")))
            elif s.startswith(("[INFO]", "[plugins]")):
                fmt.setForeground(QtGui.QColor(colors.log("#2f6f73")))
            elif s.startswith(("[OK]", "[SUCCESS]")):
                fmt.setForeground(QtGui.QColor(colors.log("#16a34a")))
            return fmt

        fixed_fonts = self._output.font().families()
        prose_fonts = text_families()
        size_step = QtGui.QTextFormat.FontSizeAdjustment

        def _insert_text(s: str, base_fmt: QtGui.QTextCharFormat) -> None:
            for part, fixed in self._line_styler.feed(s):
                fonts = fixed_fonts if fixed else prose_fonts
                base_fmt.setFontFamilies(fonts)
                # Relative to the pane's font, so changing the font size still works.
                base_fmt.setProperty(size_step, 0 if fixed else 1)
                _insert_with_links(part, base_fmt, fonts)

        def _insert_with_links(
            s: str, base_fmt: QtGui.QTextCharFormat, fonts: list[str]
        ) -> None:
            cur = 0
            for mm in self._URL_RE.finditer(s or ""):
                if mm.start() > cur:
                    cursor.insertText(s[cur : mm.start()], base_fmt)
                raw = mm.group(0)
                href = raw if not raw.lower().startswith("www.") else "https://" + raw
                # Do not construct QTextCharFormat(base_fmt): PySide builds may reject it,
                # which would fall back to plain text for the whole block.
                link_fmt = QtGui.QTextCharFormat()
                link_fmt.setAnchor(True)
                link_fmt.setAnchorHref(href)
                link_fmt.setForeground(QtGui.QColor(colors.log("#2f6f73")))
                link_fmt.setFontUnderline(True)
                link_fmt.setFontWeight(base_fmt.fontWeight())
                link_fmt.setFontItalic(base_fmt.fontItalic())
                link_fmt.setFontFamilies(fonts)
                link_fmt.setProperty(size_step, base_fmt.intProperty(size_step))
                cursor.insertText(raw, link_fmt)
                cur = mm.end()
            if cur < len(s or ""):
                cursor.insertText((s or "")[cur:], base_fmt)

        def _insert_plain_semantic(s: str) -> None:
            for line in (s or "").splitlines(keepends=True):
                _insert_text(line, _plain_line_format(line))

        def _apply(params: list[int]) -> None:
            if not params:
                params = [0]
            i = 0
            while i < len(params):
                p = params[i]
                if p == 0:
                    state.update(
                        {"fg": None, "bg": None, "bold": False, "italic": False}
                    )
                elif p == 1:
                    state["bold"] = True
                elif p == 3:
                    state["italic"] = True
                elif p == 22:
                    state["bold"] = False
                elif p == 23:
                    state["italic"] = False
                elif 30 <= p <= 37 or 90 <= p <= 97:
                    state["fg"] = colors.log(self._ansi_color(p) or "")
                elif p == 39:
                    state["fg"] = None
                elif 40 <= p <= 47 or 100 <= p <= 107:
                    state["bg"] = self._ansi_color(p, background=True)
                elif p == 49:
                    state["bg"] = None
                elif p == 38 and i + 2 < len(params) and params[i + 1] == 5:
                    state["fg"] = self._ansi_256_color(params[i + 2])
                    i += 2
                elif p == 48 and i + 2 < len(params) and params[i + 1] == 5:
                    state["bg"] = self._ansi_256_color(params[i + 2])
                    i += 2
                # SGR 4/24 underline is intentionally ignored.
                i += 1

        if not self._ansi_re.search(text):
            _insert_plain_semantic(text)
            return

        pos = 0
        for m in self._ansi_re.finditer(text):
            chunk = text[pos : m.start()]
            if chunk:
                _insert_text(chunk, _format())
            raw = m.group(0)
            params: list[int] = []
            try:
                inner = raw[2:-1]
                if inner.startswith("?"):
                    inner = inner[1:]
                for part in inner.rstrip("m").split(";"):
                    if part.strip():
                        params.append(int(part))
            except Exception:
                params = []
            _apply(params)
            pos = m.end()
        tail = text[pos:]
        if tail:
            _insert_text(tail, _format())

    def _set_welcome_text(self) -> None:
        try:
            msg = get_welcome_message(include_ascii=False)
        except Exception:
            msg = ""
        if not msg:
            return
        logo = ""
        try:
            candidates = [
                Path(__file__).resolve().parents[2] / "assets" / "uag-logo.svg",
                Path(__file__).resolve().parent / "assets" / "uag-logo.svg",
            ]
            logo_path = next((p for p in candidates if p.is_file()), None)
            if logo_path:
                logo = (
                    '<div style="text-align:center; margin-bottom:12px;">'
                    f'<img src="{logo_path.as_uri()}" width="600" '
                    'style="max-width:100%;" /></div>'
                )
        except Exception:
            pass
        html = (
            '<div style="font-family: Consolas, Menlo, Monaco, monospace; white-space: pre-wrap;">'
            + logo
            + self._escape_html(msg)
            + "</div><br>"
        )
        try:
            self._output_end_cursor().insertHtml(html)
        except Exception:
            pass

    def _show_welcome_dialog(self) -> None:
        try:
            msg = get_welcome_message(include_ascii=False)
        except Exception:
            msg = ""
        dlg = QtWidgets.QMessageBox(self)
        dlg.setWindowTitle(_("Welcome / Quick Guide"))
        dlg.setIcon(QtWidgets.QMessageBox.Information)
        dlg.setText(msg or "")
        dlg.setStandardButtons(QtWidgets.QMessageBox.Ok)
        dlg.exec()

    def _apply_font_size(self, level: int) -> None:
        """Apply font size level (0=small, 1=medium, 2=large) to UI and output."""
        if level not in (0, 1, 2):
            return
        state._FONT_SIZE_LEVEL = level

        _is_mac = sys.platform == "darwin"
        ui_sizes = state._UI_FONT_SIZES_MAC if _is_mac else state._UI_FONT_SIZES
        ui_size = ui_sizes[level]
        mono_size = state._MONO_FONT_SIZES[level]

        # Update UI font on the application
        app = QtWidgets.QApplication.instance()
        if app:
            try:
                font = text_font(ui_size)
                app.setFont(font)
                # Styled widgets and platforms with per-widget fonts ignore the
                # application font; they do inherit the window's.
                self.setFont(font)
                app.setStyleSheet(app.styleSheet())
            except Exception:
                pass

        # Update output monospace font
        try:
            _fd = QtGui.QFontDatabase()
            for _f in (
                "Cascadia Code",
                "JetBrains Mono",
                "Consolas",
                "Menlo",
                "Monaco",
            ):
                if _fd.hasFamily(_f):
                    self._output.setFont(QtGui.QFont(_f, mono_size))
                    break
            else:
                self._output.setFont(
                    QtGui.QFont(
                        QtGui.QFontDatabase.systemFont(
                            QtGui.QFontDatabase.FixedFont
                        ).family(),
                        mono_size,
                    )
                )
        except Exception:
            pass

        # Update input font
        try:
            _input_font = self._input.font()
            _input_font.setPointSize(ui_size)
            self._input.setFont(_input_font)
        except Exception:
            pass

        # Update password input font
        try:
            _pw_font = self._pw_input.font()
            _pw_font.setPointSize(ui_size)
            self._pw_input.setFont(_pw_font)
        except Exception:
            pass

        # Update status bar label font size hint via stylesheet
        try:
            _stamp = f"_fs_{level}"
            if getattr(self, "_fs_stamp", "") != _stamp:
                self._fs_stamp = _stamp
                for w in (
                    self._status_label,
                    self._usage_label,
                    self._workdir_label,
                    self._provider_model_label,
                    self._mode_label,
                ):
                    _f = w.font()
                    _f.setPointSize(max(8, ui_size - 2))
                    w.setFont(_f)
        except Exception:
            pass

        # Update menu text sizes via toolbar/menubar font
        try:
            _mb = self.menuBar()
            if _mb:
                _mb_font = _mb.font()
                _mb_font.setPointSize(ui_size)
                _mb.setFont(_mb_font)
        except Exception:
            pass

        # Update check marks
        for lv, act in self._FONT_SIZE_ACTIONS.items():
            act.setChecked(lv == level)

        _save_font_size_config(level)

        level_name = state._FONT_SIZE_NAMES.get(level, "medium")
        # Not at start-up: before the window is shown, Qt would draw the message
        # over the token counts.
        if self.isVisible():
            self.statusBar().showMessage(
                _("Font size: %(name)s") % {"name": level_name}, 3000
            )

    def __init__(self, cfg: GuiConfig):
        super().__init__()
        self.setWindowTitle("uag GUI")
        self.resize(1100, 850)
        self._attached_images: list[str] = []
        self._attached_files: list[str] = []
        self._history: list[HistoryEntry] = []
        self._hist_idx = -1
        self._load_history_from_file()
        self._log_pos = 0
        self._known_image_paths: set[str] = set()
        self._known_image_preview_paths: set[str] = set()
        self._known_file_paths: set[str] = set()
        self._attachment_seq = 0
        self._sent_preview_seq = 0
        self._ansi_re = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
        self._audio_output = QtMultimedia.QAudioOutput(self)
        try:
            self._audio_output.setVolume(0.8)
        except Exception:
            pass
        self._audio_player = QtMultimedia.QMediaPlayer(self)
        try:
            self._audio_player.setAudioOutput(self._audio_output)
        except Exception:
            pass
        self._audio_current_path = ""
        self._fs_stamp = ""

        self._sidebar = Sidebar(lambda: getattr(core, "session_store", None))
        self._sidebar.sig_new.connect(self._new_session)
        self._sidebar.sig_resume.connect(self._resume_session)
        self._sidebar.sig_export.connect(self._export_session)
        self._sidebar.sig_delete.connect(self._delete_session)
        self._shown_session_id: str | None = None
        self._resuming_id = ""
        self._was_busy = False
        self._pdf_running = False
        self._sig_pdf_finished.connect(self._on_pdf_finished)

        central = QtWidgets.QWidget()
        splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        splitter.addWidget(self._sidebar)
        splitter.addWidget(central)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([280, 820])
        self.setCentralWidget(splitter)
        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        header = QtWidgets.QFrame()
        header.setObjectName("headerBar")
        self._header_layout = QtWidgets.QHBoxLayout(header)
        self._header_layout.setContentsMargins(10, 6, 10, 6)
        self._sidebar_btn = QtWidgets.QToolButton()
        self._sidebar_btn.setText("☰")
        self._sidebar_btn.setCheckable(True)
        self._sidebar_btn.setChecked(True)
        self._sidebar_btn.setToolTip(_("Show or hide the sidebar"))
        self._sidebar_btn.toggled.connect(self._sidebar.setVisible)
        self._header_layout.addWidget(self._sidebar_btn)
        layout.addWidget(header)

        self._output = DropOutput()
        self._output.setReadOnly(True)
        self._output.setOpenExternalLinks(False)
        self._output.setOpenLinks(False)
        self._output.anchorClicked.connect(self._handle_output_anchor)
        self._icons: list[tuple[Any, Callable[..., QtGui.QIcon], tuple[int, ...]]] = []
        self._scroll_follower = ScrollFollower()
        self._line_styler = LineStyler()
        self._conversation = ConversationView(
            self._output, self._append_ansi_text, self._reset_line_style
        )
        threading.Thread(
            target=self._conversation.prepare, name="gui-markdown", daemon=True
        ).start()
        _bar = self._output.verticalScrollBar()
        _bar.valueChanged.connect(self._on_output_scrolled)
        _bar.rangeChanged.connect(self._on_output_range_changed)
        # Use a modern monospace font with fallback chain
        try:
            _fd = QtGui.QFontDatabase()
            for _f in (
                "Cascadia Code",
                "JetBrains Mono",
                "Consolas",
                "Menlo",
                "Monaco",
            ):
                if _fd.hasFamily(_f):
                    self._output.setFont(QtGui.QFont(_f, 10))
                    break
            else:
                self._output.setFont(
                    QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
                )
        except Exception:
            self._output.setFont(
                QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont)
            )
        layout.addWidget(self._output, 1)

        self._thumbs = DropThumbs()
        self._thumbs.sig_files_dropped.connect(self._on_files_dropped)
        self._thumbs.setViewMode(QtWidgets.QListView.IconMode)
        self._thumbs.setFixedHeight(120)
        self._thumbs.setIconSize(QtCore.QSize(THUMB_SIZE_PX, THUMB_SIZE_PX))
        self._thumbs.itemDoubleClicked.connect(
            lambda it: self._open_image(it.toolTip())
        )
        # The input and output areas accept drops too, so an empty strip only
        # takes space away from the conversation.
        self._thumbs.setVisible(False)
        for changed in (
            self._thumbs.model().rowsInserted,
            self._thumbs.model().rowsRemoved,
            self._thumbs.model().modelReset,
        ):
            changed.connect(self._update_thumbs_visibility)
        layout.addWidget(self._thumbs)

        input_panel = QtWidgets.QWidget()
        input_layout = QtWidgets.QVBoxLayout(input_panel)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.setSpacing(4)

        self._drop_label = QtWidgets.QLabel(_("↑ You can attach files by drag & drop"))
        self._drop_label.setObjectName("dropHint")
        input_layout.addWidget(self._drop_label)

        # Messages sent during a response, until they are used.
        self._pending_bar = QtWidgets.QWidget()
        pending_row = QtWidgets.QHBoxLayout(self._pending_bar)
        pending_row.setContentsMargins(0, 0, 0, 0)
        pending_row.setSpacing(6)
        self._pending_label = QtWidgets.QLabel()
        self._pending_label.setTextFormat(QtCore.Qt.PlainText)
        # Long text must not force the window wider.
        self._pending_label.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred
        )
        pending_row.addWidget(self._pending_label, 1)
        self._send_now_btn = QtWidgets.QPushButton(_("Stop and send now"))
        self._send_now_btn.clicked.connect(self._on_stop)
        self._next_turn_btn = QtWidgets.QPushButton(_("Next turn"))
        self._next_turn_btn.clicked.connect(self._send_in_next_turn)
        self._take_back_btn = QtWidgets.QPushButton(_("Edit"))
        self._take_back_btn.clicked.connect(self._take_back_message)
        for button in (self._send_now_btn, self._next_turn_btn, self._take_back_btn):
            pending_row.addWidget(button)
        self._pending_bar.hide()
        input_layout.addWidget(self._pending_bar)

        input_row = QtWidgets.QHBoxLayout()
        input_row.setSpacing(8)
        self._input = DropInput()
        self._input.setFixedHeight(120)
        self._input.installEventFilter(self)
        self._input.sig_files_dropped.connect(self._on_files_dropped)
        self._output.sig_files_dropped.connect(self._on_files_dropped)
        input_row.addWidget(self._input, 1)
        self._pw_input = QtWidgets.QLineEdit()
        self._pw_input.setEchoMode(QtWidgets.QLineEdit.Password)
        self._pw_input.setFixedHeight(36)
        self._pw_input.setVisible(False)
        self._pw_input.returnPressed.connect(self._on_send)
        input_row.addWidget(self._pw_input, 1)
        button_column = QtWidgets.QVBoxLayout()
        button_column.setSpacing(6)
        button_column.addStretch(1)

        self._attach_btn = QtWidgets.QPushButton("+")
        self._attach_btn.setObjectName("attachButton")
        self._attach_btn.setAccessibleName(_("Attach files"))
        self._attach_btn.setMinimumWidth(96)
        self._attach_btn.setFixedHeight(36)
        self._attach_btn.setToolTip(_("Attach files"))
        self._attach_btn.clicked.connect(self._on_choose_files)
        button_column.addWidget(self._attach_btn)

        self._stop_btn = QtWidgets.QPushButton()
        self._stop_btn.setIcon(_make_stop_icon(20))
        self._stop_btn.setIconSize(QtCore.QSize(20, 20))
        self._stop_btn.setMinimumWidth(96)
        self._stop_btn.setFixedHeight(36)
        self._stop_btn.setToolTip(_("Stop generation"))
        self._stop_btn.setStyleSheet(
            "QPushButton { color: white; background-color: #ef4444; border-radius: 6px; font-weight: bold; font-size: 14px; }"
            "QPushButton:hover { background-color: #dc2626; }"
            "QPushButton:disabled { background-color: #9ca3af; color: #d1d5db; }"
        )
        self._stop_btn.hide()
        self._stop_btn.clicked.connect(self._on_stop)
        button_column.addWidget(self._stop_btn)

        self._btn = QtWidgets.QPushButton(_("Send"))
        self._btn.setMinimumWidth(96)
        self._btn.setFixedHeight(36)
        self._btn.setToolTip(_("Send"))
        self._btn.clicked.connect(self._on_send)
        button_column.addWidget(self._btn)
        input_row.addLayout(button_column)
        input_layout.addLayout(input_row)

        layout.addWidget(input_panel)

        self._status_label = QtWidgets.QLabel("IDLE")
        self._status_label.setObjectName("statusPill")

        self._usage_label = UsageLabel()
        self.statusBar().addWidget(self._usage_label, 1)

        self._sandbox_label = QtWidgets.QLabel(
            " " + sandbox_startup_label(bool(getattr(core, "_sandbox_enabled", False)))
        )
        self.statusBar().addPermanentWidget(self._sandbox_label)

        self._workdir_label = QtWidgets.QLabel("")
        self._workdir_label.setObjectName("workdirLabel")
        # A long path must not force the window wider.
        self._workdir_label.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred
        )
        self._header_layout.addWidget(self._workdir_label, 1)
        self._header_layout.addWidget(self._status_label)
        self._last_workdir = ""

        self._provider_model_label = QtWidgets.QLabel("")
        self.statusBar().addPermanentWidget(self._provider_model_label)
        self._provider_model_text = ""

        self._mode_label = QtWidgets.QLabel("")
        self.statusBar().addPermanentWidget(self._mode_label)
        self._mode_text = ""

        # Reasoning display toggle button
        self._display_reasoning_btn = QtWidgets.QPushButton()
        self._display_reasoning_btn.setFixedWidth(28)
        self._display_reasoning_btn.setFixedHeight(22)
        self._display_reasoning_btn.setToolTip(_("Toggle reasoning display"))
        self._display_reasoning_btn.clicked.connect(self._toggle_display_reasoning)
        self._header_layout.addWidget(self._display_reasoning_btn)
        self._update_display_reasoning_btn()

        # Auto-pilot stop button
        self._auto_stop_btn = QtWidgets.QPushButton()
        self._auto_stop_btn.setIcon(_make_close_icon(16))
        self._auto_stop_btn.setIconSize(QtCore.QSize(16, 16))
        self._auto_stop_btn.setFixedWidth(28)
        self._auto_stop_btn.setFixedHeight(22)
        self._auto_stop_btn.setToolTip(_("Stop auto-pilot"))
        self._auto_stop_btn.setStyleSheet(
            "QPushButton { color: white; background-color: #f97316; border-radius: 4px; font-weight: bold; font-size: 11px; padding: 0; min-height: 0; }"
            "QPushButton:hover { background-color: #ea580c; }"
        )
        self._auto_stop_btn.hide()
        self._auto_stop_btn.clicked.connect(self._on_auto_stop)
        self._header_layout.addWidget(self._auto_stop_btn)

        self._sidebar.add_command_button(_("Command"), self._choose_command)
        self._mode_btn = self._sidebar.add_command_button(_("Mode"))
        self._sidebar.add_command_button(_("Auto-pilot"), self._start_auto_pilot)
        self._jobs_btn = self._sidebar.add_command_button(
            _("Jobs"), self._show_sub_agent_jobs
        )
        self._jobs_btn.setToolTip(_("View and manage background Sub-Agent Jobs"))
        self._sidebar.add_command_button(
            _("Memory"), lambda: self._run_command(":mem-list")
        )
        self._sidebar.add_command_button(
            _("Profile"), lambda: self._run_command(":profile")
        )
        self._job_confirmation_dialogs: dict[str, tuple[Any, Any]] = {}
        self._worker_finished = False
        # The last command given, until the worker takes it.
        self._waiting_command: dict[str, Any] | None = None

        self._monitor_timer = QtCore.QTimer(self)
        self._monitor_timer.timeout.connect(self._update_ui_from_log)
        self._monitor_timer.start(200)

        # initial mode label
        self._update_mode_label()

        self._thread = QtCore.QThread()
        self._worker = ScheckWorker(cfg)
        self._worker.moveToThread(self._thread)
        self._worker.sig_finished.connect(self._thread.quit)
        self._worker.sig_finished.connect(self._on_worker_finished)
        self._worker.sig_history_bootstrap.connect(self._on_history_bootstrap)
        self._worker.sig_image_event.connect(self._on_image_event)
        self._worker.sig_job_notice.connect(self._on_sub_agent_job_notice)
        self._worker.sig_job_confirmation_request.connect(
            self._on_job_confirmation_request
        )
        self._worker.sig_job_confirmation_cancel.connect(
            self._on_job_confirmation_cancel
        )
        self._worker.sig_token_usage.connect(self._usage_label.set_usage)
        self._worker.sig_inception_diffusion.connect(self._on_inception_diffusion)
        self._thread.started.connect(self._worker.run)
        self._thread.start()

        self._set_welcome_text()

        try:
            help_menu = self.menuBar().addMenu(_("Help"))
            self._set_icon(help_menu.menuAction(), _make_help_icon, 22)
            act = help_menu.addAction(_("Welcome / Quick Guide"))
            self._set_icon(act, _make_help_icon, 18)
            act.triggered.connect(self._show_welcome_dialog)
        except Exception:
            pass

        # Artifact maintenance menu. Cleanup is dry-run by default and the
        # execution path still requires the retention policy to opt in.
        try:
            maintenance_menu = self.menuBar().addMenu(_("Maintenance"))
            cleanup_act = maintenance_menu.addAction(_("Artifact cleanup report"))
            cleanup_act.triggered.connect(self._show_artifact_cleanup_report)
        except Exception:
            pass

        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Return"), self).activated.connect(
            self._on_send
        )
        QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Enter"), self).activated.connect(
            self._on_send
        )

        # View menu (font size)
        try:
            view_menu = self.menuBar().addMenu(_("View"))
            self._set_icon(view_menu.menuAction(), _make_font_icon, 22, 15)
            font_group = QtGui.QActionGroup(self)
            font_group.setExclusive(True)
            for lv in (0, 1, 2):
                name = state._FONT_SIZE_NAMES[lv]
                act = view_menu.addAction(_("Font: %(name)s") % {"name": name})
                self._set_icon(act, _make_font_icon, 18, 9 + lv * 3)
                act.setCheckable(True)
                act.setChecked(lv == state._FONT_SIZE_LEVEL)
                act.triggered.connect(
                    lambda checked, _level=lv: (
                        self._apply_font_size(_level) if checked else None
                    )
                )
                font_group.addAction(act)
                self._FONT_SIZE_ACTIONS[lv] = act
            view_menu.addSeparator()
            theme_group = QtGui.QActionGroup(self)
            for mode, label in (
                ("system", _("Theme: system")),
                ("light", _("Theme: light")),
                ("dark", _("Theme: dark")),
            ):
                act = view_menu.addAction(label)
                act.setCheckable(True)
                act.setChecked(mode == state._THEME_MODE)
                act.triggered.connect(
                    lambda _checked, _mode=mode: self._choose_theme(_mode)
                )
                theme_group.addAction(act)
            # Kept, as dropping the wrapper can end the connection.
            self._style_hints = QtGui.QGuiApplication.styleHints()
            self._style_hints.colorSchemeChanged.connect(self._on_system_theme_changed)
        except Exception:
            pass

        # Mode menu
        try:
            mode_menu = self.menuBar().addMenu(_("Mode"))
            self._set_icon(mode_menu.menuAction(), _make_reasoning_icon, 22)
            self._mode_btn.setMenu(mode_menu)

            act_r_off = mode_menu.addAction(_("Reasoning: off"))
            self._set_icon(act_r_off, _make_reasoning_icon)
            act_r_off.triggered.connect(lambda: self._set_reasoning("0"))

            act_r_auto = mode_menu.addAction(_("Reasoning: auto"))
            self._set_icon(act_r_auto, _make_reasoning_icon)
            act_r_auto.triggered.connect(lambda: self._set_reasoning("auto"))
            act_r_min = mode_menu.addAction(_("Reasoning: minimal"))
            self._set_icon(act_r_min, _make_reasoning_icon)
            act_r_min.triggered.connect(lambda: self._set_reasoning("minimal"))
            act_r_low = mode_menu.addAction(_("Reasoning: low"))
            self._set_icon(act_r_low, _make_reasoning_icon)
            act_r_low.triggered.connect(lambda: self._set_reasoning("1"))
            act_r_mid = mode_menu.addAction(_("Reasoning: medium"))
            self._set_icon(act_r_mid, _make_reasoning_icon)
            act_r_mid.triggered.connect(lambda: self._set_reasoning("2"))
            act_r_high = mode_menu.addAction(_("Reasoning: high"))
            self._set_icon(act_r_high, _make_reasoning_icon)
            act_r_high.triggered.connect(lambda: self._set_reasoning("3"))

            act_r_xhigh = mode_menu.addAction(_("Reasoning: xhigh"))
            self._set_icon(act_r_xhigh, _make_reasoning_icon)
            act_r_xhigh.triggered.connect(lambda: self._set_reasoning("xhigh"))
            act_r_max = mode_menu.addAction(_("Reasoning: max"))
            self._set_icon(act_r_max, _make_reasoning_icon)
            act_r_max.triggered.connect(lambda: self._set_reasoning("max"))

            mode_menu.addSeparator()

            act_v_off = mode_menu.addAction(_("Verbosity: off"))
            self._set_icon(act_v_off, _make_detail_icon)
            act_v_off.triggered.connect(lambda: self._set_verbosity("0"))
            act_v_low = mode_menu.addAction(_("Verbosity: low"))
            self._set_icon(act_v_low, _make_detail_icon)
            act_v_low.triggered.connect(lambda: self._set_verbosity("1"))
            act_v_mid = mode_menu.addAction(_("Verbosity: medium"))
            self._set_icon(act_v_mid, _make_detail_icon)
            act_v_mid.triggered.connect(lambda: self._set_verbosity("2"))
            act_v_high = mode_menu.addAction(_("Verbosity: high"))
            self._set_icon(act_v_high, _make_detail_icon)
            act_v_high.triggered.connect(lambda: self._set_verbosity("3"))

            QtGui.QShortcut(QtGui.QKeySequence("Ctrl+R"), self).activated.connect(
                lambda: self._set_reasoning("auto")
            )
        except Exception:
            pass

        # Apply saved font size after UI is built
        try:
            self._apply_font_size(state._FONT_SIZE_LEVEL)
        except Exception:
            pass

    def _show_artifact_cleanup_report(self) -> None:
        """Show the active-session Artifact cleanup report without deleting."""
        try:
            report_fn = getattr(core, "artifact_cleanup_report", None)
            if not callable(report_fn):
                QtWidgets.QMessageBox.information(
                    self, _("Artifact cleanup"), _("Session storage is not enabled.")
                )
                return
            report = report_fn()
            candidates = report.get("candidate_count", 0)
            missing = report.get("missing_count", 0)
            message = _(
                "Cleanup candidates: %(candidates)s\nMissing files: %(missing)s\n\n"
                "No files were deleted."
            ) % {"candidates": candidates, "missing": missing}
            QtWidgets.QMessageBox.information(
                self, _("Artifact cleanup report"), message
            )
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, _("Artifact cleanup"), str(exc))

    def _update_mode_label(self) -> None:
        try:
            r = get_reasoning_mode()
            v = get_verbosity_mode()
            txt = f"reasoning={r} verbosity={v}"
        except Exception:
            txt = ""

        if txt and txt != getattr(self, "_mode_text", ""):
            self._mode_text = txt
            try:
                self._mode_label.setText(" " + txt)
            except Exception:
                pass
        self._update_display_reasoning_btn()

    def _toggle_display_reasoning(self) -> None:
        """Toggle the display-reasoning flag."""
        try:
            apply_reasoning_arg("")
            self._update_display_reasoning_btn()
            print(
                _("[display_reasoning] %(state)s")
                % {"state": "ON" if get_display_reasoning() else "OFF"}
            )
        except Exception as e:
            print(_("[display_reasoning] error: %(err)s") % {"err": e})

    def _update_display_reasoning_btn(self) -> None:
        enabled = get_display_reasoning()
        if enabled:
            self._display_reasoning_btn.setText("🧠")
            self._display_reasoning_btn.setStyleSheet(
                "QPushButton { color: white; background-color: #2f6f73; border-radius: 4px; font-weight: bold; font-size: 11px; padding: 0; min-height: 0; }"
                "QPushButton:hover { background-color: #285f63; }"
            )
        else:
            self._display_reasoning_btn.setText("🧠")
            self._display_reasoning_btn.setStyleSheet(
                "QPushButton { color: #9ca3af; background-color: #374151; border-radius: 4px; font-weight: bold; font-size: 11px; padding: 0; min-height: 0; }"
                "QPushButton:hover { background-color: #4b5563; }"
            )

    def _set_reasoning(self, arg: str) -> None:
        try:
            new_mode = apply_reasoning_arg(arg)
            print(_("[mode] reasoning=%(mode)s") % {"mode": new_mode})
        except Exception:
            print(
                _(
                    ":r [0|1|2|3|auto|minimal|xhigh]  (0=off, 1=low, 2=medium, 3=high; auto/minimal/xhigh)"
                )
            )
        self._update_mode_label()

    def _set_verbosity(self, arg: str) -> None:
        try:
            new_mode = apply_verbosity_arg(arg)
            print(_("[mode] verbosity=%(mode)s") % {"mode": new_mode})
        except Exception:
            print(_(":v [0|1|2|3]  (0=off, 1=low, 2=medium, 3=high; no arg=keep)"))
        self._update_mode_label()

    def _update_ui_from_log(self):
        try:
            with state._log_lock:
                session_start = state.take_session_log_start()
                if session_start is not None:
                    self._log_pos = session_start
                segments, self._log_pos = read_segments(
                    state._log_buffer, self._log_pos
                )
            new_data = "".join(text for _kind, text in segments)

            if session_start is not None:
                self._conversation.clear()
                self._append_ansi_text(f"--- {_('New session')} ---\n\n")
                self._scroll_output_to_end()

            if new_data:
                clean_text = self._ansi_re.sub("", new_data)

                # keep mode label updated even when status doesn't change
                self._update_mode_label()

                if not hasattr(self, "_tty_partial_line"):
                    self._tty_partial_line = ""  # type: ignore[attr-defined]

                def _normalize_stream_chunk(chunk: str) -> str:
                    out_parts: list[str] = []
                    cur = self._tty_partial_line  # type: ignore[attr-defined]
                    for ch in chunk:
                        if ch == "\r":
                            cur = ""
                            continue
                        if ch == "\n":
                            out_parts.append(cur + "\n")
                            cur = ""
                            continue
                        oc = ord(ch)
                        if ch == "\t" or oc >= 0x20:
                            cur += ch
                    self._tty_partial_line = cur  # type: ignore[attr-defined]
                    return "".join(out_parts)

                clean_text = _normalize_stream_chunk(clean_text)

                states = re.findall(r"\[STATE\]\s+(\w+)(?:\s+\[(.*?)\])?", clean_text)
                if states:
                    last_st, last_lb = states[-1]
                    # Show/hide stop button based on busy state
                    is_busy = last_st.upper() == "BUSY"
                    self._set_status(last_lb or last_st, is_busy)
                    if is_busy:
                        self._stop_btn.show()
                    else:
                        self._stop_btn.hide()

                try:
                    mprov = re.findall(
                        r"^\[INFO\]\s+LLM provider\s*=\s*(.+)$",
                        clean_text,
                        flags=re.MULTILINE,
                    )
                    mdep = re.findall(
                        r"^\[INFO\]\s+model\(deployment\)\s*=\s*(.+)$",
                        clean_text,
                        flags=re.MULTILINE,
                    )
                    if mprov:
                        self._provider_model_text = f"provider={mprov[-1].strip()}"
                    if mdep:
                        ptxt = getattr(self, "_provider_model_text", "")
                        mtxt = f"model={mdep[-1].strip()}"
                        self._provider_model_text = (
                            (ptxt + " " + mtxt).strip() if ptxt else mtxt
                        )
                    if getattr(self, "_provider_model_text", ""):
                        self._provider_model_label.setText(
                            " " + self._provider_model_text
                        )
                except Exception:
                    pass

                items = []
                try:
                    items = self._collect_generated_image_paths()
                except Exception:
                    pass

                for p in items:
                    if p and os.path.exists(p):
                        self._append_image_preview(p, "GEN")

                audio_items = []
                try:
                    audio_items = self._collect_generated_audio_paths()
                except Exception:
                    pass

                for p in audio_items:
                    if p and os.path.exists(p):
                        self._append_audio_preview(p, "GENA")

                for kind, text in segments:
                    visible = self._visible_output(text)
                    if not visible:
                        continue
                    try:
                        self._conversation.feed(kind, visible)
                    except Exception:
                        self._output_end_cursor().insertText(visible)

            # The GUI must not use the redirected [STATE] log as its source of
            # truth. In GUI mode status lines can be coalesced with streamed
            # output (and some paths intentionally suppress them), while
            # core.set_status() has already updated the authoritative state.
            # Reading the shared state here also covers tool/LLM transitions
            # that happen without a corresponding complete log line.
            try:
                with core.status_lock:
                    busy = bool(core.status_busy)
                    label = str(core.status_label or ("BUSY" if busy else "IDLE"))
                self._set_status(label, busy)
                # Only after a quiet pass: the last words may still be on their way.
                if not busy and not new_data:
                    self._conversation.finish()
                self._sync_sidebar(busy)
                if busy:
                    self._stop_btn.show()
                else:
                    self._stop_btn.hide()
            except Exception:
                pass

            try:
                outcome = project_round_outcome(
                    getattr(core, "_last_round_outcome", {}) or {}
                )
                outcome_key = round_outcome_key(outcome)
                if outcome and outcome_key != getattr(
                    self, "_last_round_outcome_key", None
                ):
                    self._last_round_outcome_key = outcome_key
                    self.statusBar().showMessage(
                        "[ROUND] "
                        + json.dumps(
                            outcome, ensure_ascii=False, separators=(",", ":")
                        ),
                        5000,
                    )
            except Exception:
                pass

            self._clear_command_waits()
            self._sync_pending_bar()
            keep_leaving(core)
            with core.human_ask_lock:
                active = core.human_ask_active
                is_password = core.human_ask_is_password

            is_pw_mode = bool(active and is_password)
            if is_pw_mode != self._pw_input.isVisible():
                self._pw_input.setVisible(is_pw_mode)
                self._input.setVisible(not is_pw_mode)
                if is_pw_mode:
                    self._pw_input.setFocus()
                else:
                    self._input.setFocus()

            if active:
                msg = (
                    _("Enter password...")
                    if is_password
                    else _("Enter response for human_ask...")
                )
                self._input.setPlaceholderText(msg)
                self._pw_input.setPlaceholderText(msg)
            else:
                self._input.setPlaceholderText(_("Enter a message..."))

            try:
                cwd = os.getcwd()
                if cwd != self._last_workdir:
                    self._last_workdir = cwd
                    self._workdir_label.setText(cwd)
                    self._workdir_label.setToolTip(cwd)
                    self._sidebar.refresh()
            except Exception:
                pass

            # Auto-pilot stop button visibility
            try:
                if core.auto_pilot_active:
                    self._auto_stop_btn.show()
                else:
                    self._auto_stop_btn.hide()
            except Exception:
                pass

        except Exception:
            pass

    def _update_thumbs_visibility(self, *_args: Any) -> None:
        try:
            self._thumbs.setVisible(self._thumbs.count() > 0)
        except RuntimeError:
            pass  # the strip empties while the window is being destroyed

    def _set_icon(
        self, target: Any, make: Callable[..., QtGui.QIcon], *args: int
    ) -> None:
        """Set an icon that is drawn again when the theme changes."""
        self._icons.append((target, make, args))
        target.setIcon(make(*args))

    def _choose_theme(self, mode: str) -> None:
        state._THEME_MODE = mode
        _save_theme_config(mode)
        self._apply_theme()

    def _on_system_theme_changed(self, *_args: Any) -> None:
        follows = state._THEME_MODE == "system"
        if follows and system_is_dark() != current_theme().dark:
            self._apply_theme()

    def _apply_theme(self) -> None:
        app = QtWidgets.QApplication.instance()
        before = current_theme()
        colors = apply_theme(app, state._THEME_MODE)
        if colors.dark == before.dark:
            return
        for target, make, args in self._icons:
            target.setIcon(make(*args))
        self._conversation.recolor(colors.recolored)

    def _set_status(self, label: str, busy: bool) -> None:
        self._status_label.setText(label)
        if self._status_label.property("busy") != busy:
            self._status_label.setProperty("busy", busy)
            # Stylesheet rules on a property apply only after re-polishing.
            self._status_label.style().unpolish(self._status_label)
            self._status_label.style().polish(self._status_label)

    def _sync_sidebar(self, busy: bool) -> None:
        """Refresh the list when the session changes or a response finishes."""
        session_id = str(getattr(core, "session_id", "") or "")
        changed = session_id != self._shown_session_id
        if changed or (self._was_busy and not busy):
            self._shown_session_id = session_id
            self._sidebar.refresh(session_id)
        self._was_busy = busy
        if session_id and session_id == self._resuming_id:
            self._resuming_id = ""
            self._show_resumed_conversation(session_id)

    def _run_command(self, command: str) -> None:
        self._scroll_output_to_end()
        self._queue_command({"kind": "command", "text": command, "echo": True})

    def _queue_command(self, event: dict[str, Any]) -> None:
        """Give the worker a command, and say so if it cannot run at once.

        The worker handles one event at a time, so a command waits for the end
        of a response, for an answer to a question and for the startup.
        """
        if self._tell_if_not_running():
            return
        pending_messages.PENDING.send(core.event_queue, event, waiting=False)
        self._waiting_command = event
        if getattr(core, "status_busy", False) or core.human_ask_active:
            self._show_command_waits(event)
        else:
            QtCore.QTimer.singleShot(1000, lambda: self._show_command_waits(event))

    def _show_command_waits(self, event: dict[str, Any]) -> None:
        if event is not self._waiting_command or event.get("started"):
            return
        text = (
            _("%(command)s runs after you have answered the question.")
            if core.human_ask_active
            else _("%(command)s runs as soon as the agent is free.")
        )
        self.statusBar().showMessage(text % {"command": event["text"]})

    def _clear_command_waits(self) -> None:
        event = self._waiting_command
        if event is not None and event.get("started"):
            self._waiting_command = None
            self.statusBar().clearMessage()

    def _on_worker_finished(self) -> None:
        self._worker_finished = True

    def _tell_if_not_running(self) -> bool:
        """After a failed start nothing reads the queue any more."""
        if not self._worker_finished:
            return False
        print(
            _("[ERROR] The agent is not running. Fix the error above and restart UAG.")
        )
        return True

    def _choose_command(self) -> None:
        dialog = CommandDialog(self)
        if dialog.exec() and dialog.command():
            self._input.setPlainText(dialog.command())
            self._input.moveCursor(QtGui.QTextCursor.End)
            self._input.setFocus()

    def _start_auto_pilot(self) -> None:
        dialog = AutoPilotDialog(self)
        if dialog.exec() and dialog.command():
            self._run_command(dialog.command())

    def _new_session(self) -> None:
        self._resuming_id = ""
        self._switch_session(":sessions new")

    def _resume_session(self, session_id: str) -> None:
        self._resuming_id = session_id
        self._switch_session(f":sessions load {session_id}")

    def _switch_session(self, command: str) -> None:
        self._scroll_output_to_end()
        if self._tell_if_not_running():
            return
        pending_messages.PENDING.send(
            core.event_queue, {"kind": "command", "text": command}, waiting=False
        )
        if leave_turn_if_asking(core):
            print("\n[INTERRUPT] " + _("Stop requested by user."))
        elif getattr(core, "status_busy", False):
            self.statusBar().showMessage(
                _("The session will open when the current response finishes."), 5000
            )

    def _show_resumed_conversation(self, session_id: str) -> None:
        try:
            messages = recent_conversation(core.session_store, session_id)
        except Exception as exc:
            messages = []
            print(f"[WARN] {exc}")
        if not messages:
            return
        heading = _("Last %(count)s messages of this session") % {
            "count": len(messages)
        }
        self._conversation.feed("output", f"\n--- {heading} ---\n")
        for role, text in messages:
            if role == "user":
                self._conversation.feed("user", text)
            else:
                self._conversation.add_answer(text)
        self._scroll_output_to_end()

    def _delete_session(self, session_id: str) -> None:
        title = _("Delete session")
        question = _("Delete this session? This cannot be undone.")
        if (
            QtWidgets.QMessageBox.question(self, title, question)
            != QtWidgets.QMessageBox.Yes
        ):
            return
        # A queued resume may have made it the active session meanwhile.
        if session_id in {
            str(getattr(core, "session_id", "") or ""),
            self._resuming_id,
        }:
            return
        try:
            core.session_store.delete_session(session_id)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, title, str(exc))
        self._sidebar.refresh()

    def _export_session(self, session_id: str, title: str) -> None:
        if self._pdf_running:
            self.statusBar().showMessage(_("Creating the PDF..."), 5000)
            return
        dialog = PdfOptionsDialog(self)
        if not dialog.exec():
            return
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self,
            _("Export as PDF"),
            os.path.join(os.getcwd(), pdf_file_name(title)),
            "PDF (*.pdf)",
        )
        if path:
            self._start_pdf_export(session_id, path, dialog.options())

    def _start_pdf_export(
        self, session_id: str, path: str, options: dict[str, Any]
    ) -> None:
        """Export on another thread: rendering a long session takes seconds."""
        store = core.session_store

        def work() -> None:
            try:
                result = export_session_pdf(store, session_id, path, **options)
            except Exception as exc:
                result = json.dumps({"ok": False, "msg": str(exc)})
            try:
                self._sig_pdf_finished.emit(result)
            except RuntimeError:
                pass  # the window was closed meanwhile

        self._pdf_running = True
        self.statusBar().showMessage(_("Creating the PDF..."))
        threading.Thread(target=work, name="gui-pdf-export", daemon=True).start()

    @QtCore.Slot(str)
    def _on_pdf_finished(self, result: str) -> None:
        self._pdf_running = False
        self.statusBar().clearMessage()
        payload = json.loads(result)
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle(_("Export as PDF"))
        box.setText(str(payload.get("msg") or ""))
        files = (payload.get("d") or {}).get("saved_files") or []
        box.setIcon(
            QtWidgets.QMessageBox.Information
            if payload.get("ok")
            else QtWidgets.QMessageBox.Warning
        )
        box.addButton(QtWidgets.QMessageBox.Close)
        if payload.get("ok") and files:
            open_button = box.addButton(
                _("Open the PDF"), QtWidgets.QMessageBox.AcceptRole
            )
            url = QtCore.QUrl.fromLocalFile(os.path.abspath(files[0]))
            open_button.clicked.connect(lambda: QtGui.QDesktopServices.openUrl(url))
        box.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        box.open()

    def _on_choose_files(self):
        try:
            paths = QtWidgets.QFileDialog.getOpenFileNames(
                self,
                _("Attach files"),
                os.getcwd(),
                _("All Files (*)"),
            )[0]
            if paths:
                self._on_files_dropped(paths)
        except Exception:
            pass

    def _on_files_dropped(self, ps):
        self._attachment_seq += 1
        for i, p in enumerate(ps):
            if os.path.splitext(p)[1].lower() in IMAGE_EXTS:
                self._attached_images.append(p)
                self._add_thumb(p, f"ATT:{self._attachment_seq}:{i}")
            else:
                self._attached_files.append(p)
                self._add_file_item(p, f"ATT:{self._attachment_seq}:{i}")

    def _collect_generated_image_paths(self) -> list[str]:
        paths: list[str] = []
        seen: set[str] = set()

        def _add(candidate: Any) -> None:
            p = _gui_norm_path(candidate)
            if not p or p in seen:
                return
            seen.add(p)
            paths.append(p)

        worker = getattr(self, "_worker", None)
        msgs = getattr(worker, "messages", []) if worker is not None else []

        for msg in reversed(msgs[-20:]):
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            if role not in ("assistant", "tool"):
                continue

            for att in msg.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                att = materialize_attachment(
                    att, get_state_dir() / "remote_attachments"
                )
                if str(att.get("type") or "").lower() not in (
                    "image",
                    "image/png",
                    "image/jpeg",
                ):
                    continue
                _add(
                    att.get("saved_path")
                    or att.get("path")
                    or att.get("file_path")
                    or att.get("name")
                )

            _add(msg.get("saved_path"))
            for item in msg.get("saved_files") or []:
                _add(item)

        return paths

    def _collect_generated_audio_paths(self) -> list[str]:
        paths: list[str] = []
        seen: set[str] = set()

        def _add(candidate: Any) -> None:
            p = _gui_norm_path(candidate)
            if not p or p in seen:
                return
            seen.add(p)
            paths.append(p)

        worker = getattr(self, "_worker", None)
        msgs = getattr(worker, "messages", []) if worker is not None else []

        for msg in reversed(msgs[-20:]):
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            if role not in ("assistant", "tool"):
                continue

            for att in msg.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                if str(att.get("type") or "").lower() not in (
                    "audio",
                    "audio/mpeg",
                    "audio/mp3",
                    "audio/wav",
                    "audio/x-wav",
                    "audio/mp4",
                    "audio/aac",
                    "audio/flac",
                    "audio/ogg",
                    "audio/opus",
                    "audio/webm",
                ):
                    continue
                _add(
                    att.get("saved_path")
                    or att.get("path")
                    or att.get("file_path")
                    or att.get("name")
                )

            p = _gui_norm_path(msg.get("saved_path"))
            if p and os.path.splitext(p)[1].lower() in AUDIO_EXTS:
                _add(p)

            for item in msg.get("saved_files") or []:
                if os.path.splitext(_gui_norm_path(item))[1].lower() in AUDIO_EXTS:
                    _add(item)

        return paths

    def _collect_generated_image_entries(self):
        entries = []
        worker = getattr(self, "_worker", None)
        msgs = getattr(worker, "messages", []) if worker is not None else []

        for mi, msg in enumerate(reversed(msgs[-20:])):
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            if role not in ("assistant", "tool"):
                continue

            ai = 0
            for att in msg.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                if str(att.get("type") or "").lower() not in (
                    "image",
                    "image/png",
                    "image/jpeg",
                ):
                    continue
                p = _gui_norm_path(
                    att.get("saved_path")
                    or att.get("path")
                    or att.get("file_path")
                    or att.get("name")
                )
                if p:
                    entries.append((f"m{mi}:a{ai}", p))
                    ai += 1

            p = _gui_norm_path(msg.get("saved_path"))
            if p:
                entries.append((f"m{mi}:s", p))

            for si, item in enumerate(msg.get("saved_files") or []):
                p = _gui_norm_path(item)
                if p:
                    entries.append((f"m{mi}:f{si}", p))

        return entries

    def _find_generated_image_url(self, path: str) -> str:
        worker = getattr(self, "_worker", None)
        msgs = getattr(worker, "messages", []) if worker is not None else []
        target = (path or "").strip()
        if not target:
            return ""
        for msg in reversed(msgs[-20:]):
            if not isinstance(msg, dict):
                continue
            for att in msg.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                if str(att.get("type") or "").lower() not in (
                    "image",
                    "image/png",
                    "image/jpeg",
                ):
                    continue
                att_path = _gui_norm_path(
                    att.get("saved_path")
                    or att.get("path")
                    or att.get("file_path")
                    or att.get("name")
                    or ""
                )
                if att_path != target:
                    continue
                return str(
                    att.get("url")
                    or att.get("source_url")
                    or att.get("original_url")
                    or ""
                )
        return ""

    def _append_image_preview(self, path, prefix):
        path = _gui_norm_path(path)
        key = f"{prefix}:{path}"
        if key in self._known_image_preview_paths:
            return
        self._known_image_preview_paths.add(key)

        def _load():
            try:
                if not os.path.exists(path):
                    self._known_image_preview_paths.discard(key)
                    return

                try:
                    src = image_file_to_data_url(path, max_bytes=8_000_000)
                except Exception:
                    src = Path(path).resolve().as_uri()

                remote_url = self._find_generated_image_url(path)
                download_href = (
                    f"{remote_url}#download"
                    if remote_url
                    else Path(path).resolve().as_uri() + "#download"
                )
                link = current_theme().accent
                html_block = (
                    f'<a href="{html.escape(Path(path).resolve().as_uri(), quote=True)}">'
                    f'<img src="{html.escape(src, quote=True)}" '
                    'style="max-width:360px; max-height:280px; border:0; margin:0; padding:0; display:block;"/>'
                    "</a>"
                    f'<div style="font-size:11px; margin-top:2px;">'
                    f'<a href="{html.escape(download_href, quote=True)}" style="color:{link}; text-decoration:underline;">Download</a>'
                    "</div>"
                )
                self._conversation.finish()
                cursor = self._output_end_cursor()
                cursor.insertHtml(html_block)
                cursor.insertHtml("<br/>")
            except Exception:
                self._known_image_preview_paths.discard(key)

        QtCore.QTimer.singleShot(1000, _load)

    def _add_thumb(self, path, prefix):
        path = _gui_norm_path(path)
        key = f"{prefix}:{path}"
        if key in self._known_image_paths:
            return
        self._known_image_paths.add(key)

        def _load():
            try:
                if not os.path.exists(path):
                    self._known_image_paths.discard(key)
                    return
                reader = QtGui.QImageReader(path)
                if not reader.canRead():
                    try:
                        print(
                            "[GUI][add_thumb] "
                            + _("cannot read image")
                            + " "
                            + json.dumps(
                                {
                                    "path": path,
                                    "format": (
                                        str(
                                            reader.format()
                                            .data()
                                            .decode(errors="ignore")
                                        )
                                        if reader.format()
                                        else ""
                                    ),
                                },
                                ensure_ascii=False,
                            )
                        )
                    except Exception:
                        pass
                    return
                img = reader.read()
                if img.isNull():
                    return
                pix = QtGui.QPixmap.fromImage(
                    img.scaled(
                        THUMB_SIZE_PX,
                        THUMB_SIZE_PX,
                        QtCore.Qt.KeepAspectRatio,
                        QtCore.Qt.SmoothTransformation,
                    )
                )
                it = QtWidgets.QListWidgetItem(
                    QtGui.QIcon(pix), f"{prefix}:{os.path.basename(path)}"
                )
                it.setToolTip(path)
                self._thumbs.addItem(it)
            except Exception:
                pass

        QtCore.QTimer.singleShot(1000, _load)

    def _add_file_item(self, path, prefix):
        path = _gui_norm_path(path)
        key = f"{prefix}:{path}"
        if key in self._known_file_paths:
            return
        self._known_file_paths.add(key)

        def _load():
            try:
                if not os.path.exists(path):
                    self._known_file_paths.discard(key)
                    return
                file_info = QtCore.QFileInfo(path)
                icon_provider = QtWidgets.QFileIconProvider()
                icon = icon_provider.icon(file_info)
                it = QtWidgets.QListWidgetItem(icon, os.path.basename(path))
                it.setToolTip(path)
                self._thumbs.addItem(it)
            except Exception:
                self._known_file_paths.discard(key)

        QtCore.QTimer.singleShot(1000, _load)

    def _open_image(self, p):
        try:
            p = _gui_norm_path(p)
            if sys.platform == "win32":
                os.startfile(p)
            elif sys.platform == "darwin":
                import subprocess

                subprocess.Popen(["open", p])
            else:
                import subprocess

                subprocess.Popen(["xdg-open", p])
        except Exception:
            pass

    def _is_audio_path(self, p):
        p = _gui_norm_path(p).lower()
        return bool(p and os.path.splitext(p)[1] in AUDIO_EXTS)

    def _append_audio_preview(self, path, prefix):
        path = _gui_norm_path(path)
        key = f"{prefix}:{path}"
        if key in self._known_file_paths:
            return
        self._known_file_paths.add(key)

        def _load():
            try:
                if not os.path.exists(path):
                    self._known_file_paths.discard(key)
                    return
                title = html.escape(os.path.basename(path), quote=True)
                file_uri = Path(path).resolve().as_uri()
                link = current_theme().accent
                html_block = (
                    '<div style="max-width:360px; border:1px solid #ddd; border-radius:6px; padding:6px; margin-top:4px;">'
                    f'<div style="font-size:12px; margin-bottom:4px;">{title}</div>'
                    '<div style="font-size:11px; line-height:1.6;">'
                    f'<a href="audio-play:{html.escape(path, quote=True)}" style="color:{link}; text-decoration:underline;">Play</a>'
                    " &nbsp;"
                    f'<a href="audio-stop:" style="color:{link}; text-decoration:underline;">Stop</a>'
                    " &nbsp;"
                    f'<a href="{html.escape(file_uri, quote=True)}#download" style="color:{link}; text-decoration:underline;">Download</a>'
                    "</div>"
                    "</div>"
                )
                self._conversation.finish()
                cursor = self._output_end_cursor()
                cursor.insertHtml(html_block)
                cursor.insertHtml("<br/>")
            except Exception:
                self._known_file_paths.discard(key)

        QtCore.QTimer.singleShot(1000, _load)

    def _handle_output_anchor(self, url):
        try:
            scheme = (url.scheme() or "").lower()
            if scheme == "uag-fold":
                self._conversation.toggle(int(url.path()))
                return
            if scheme == "file" and url.fragment() == "download":
                src = Path(url.toLocalFile())
                if not src.exists():
                    return

                download_dir = QtCore.QStandardPaths.writableLocation(
                    QtCore.QStandardPaths.DownloadLocation
                ) or str(Path.home() / "Downloads")
                dest_dir = Path(download_dir)
                try:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                except Exception:
                    dest_dir = Path.home()

                target = dest_dir / src.name
                if target.exists():
                    stem, suffix = src.stem, src.suffix
                    idx = 1
                    while True:
                        candidate = dest_dir / f"{stem}_{idx}{suffix}"
                        if not candidate.exists():
                            target = candidate
                            break
                        idx += 1

                shutil.copy2(str(src), str(target))
                try:
                    self.statusBar().showMessage(
                        _("Downloaded to") + f" {target}",
                        5000,
                    )
                except Exception:
                    pass
                return

            if scheme in ("http", "https") and url.fragment() == "download":
                download_dir = QtCore.QStandardPaths.writableLocation(
                    QtCore.QStandardPaths.DownloadLocation
                ) or str(Path.home() / "Downloads")
                dest_dir = Path(download_dir)
                try:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                except Exception:
                    dest_dir = Path.home()

                base = Path(unquote(url.path())).name or "download.png"
                if not os.path.splitext(base)[1]:
                    base += ".png"
                target = dest_dir / base
                if target.exists():
                    stem, suffix = target.stem, target.suffix
                    idx = 1
                    while True:
                        candidate = dest_dir / f"{stem}_{idx}{suffix}"
                        if not candidate.exists():
                            target = candidate
                            break
                        idx += 1

                req = Request(
                    url.toString().split("#", 1)[0], headers={"User-Agent": "uag-gui"}
                )
                with urlopen(req) as resp:
                    data = resp.read()
                with open(target, "wb") as f:
                    f.write(data)
                try:
                    self.statusBar().showMessage(
                        _("Downloaded to") + f" {target}",
                        5000,
                    )
                except Exception:
                    pass
                return

            if scheme == "uag-download":
                raw = unquote(url.toString().split(":", 1)[1])
                if raw.startswith("/") and re.match(r"^/[A-Za-z]:[\\/]", raw):
                    raw = raw[1:]
                src = Path(raw)
                if not src.exists():
                    return
                download_dir = QtCore.QStandardPaths.writableLocation(
                    QtCore.QStandardPaths.DownloadLocation
                ) or str(Path.home() / "Downloads")
                dest_dir = Path(download_dir)
                try:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                except Exception:
                    dest_dir = Path.home()
                target = dest_dir / src.name
                if target.exists():
                    stem, suffix = src.stem, src.suffix
                    idx = 1
                    while True:
                        candidate = dest_dir / f"{stem}_{idx}{suffix}"
                        if not candidate.exists():
                            target = candidate
                            break
                        idx += 1
                shutil.copy2(str(src), str(target))
                try:
                    self.statusBar().showMessage(
                        _("Downloaded to") + f" {target}",
                        5000,
                    )
                except Exception:
                    pass
                return

            if scheme == "audio-play":
                raw = unquote(url.toString().split(":", 1)[1])
                if raw.startswith("/") and re.match(r"^/[A-Za-z]:[\\/]", raw):
                    raw = raw[1:]
                src = Path(raw)
                if not src.exists():
                    return
                try:
                    self._audio_current_path = str(src)
                    self._audio_player.setSource(QtCore.QUrl.fromLocalFile(str(src)))
                    self._audio_player.play()
                    self.statusBar().showMessage(
                        _("Playing") + f" {src.name}",
                        3000,
                    )
                except Exception:
                    pass
                return

            if scheme == "audio-stop":
                try:
                    self._audio_player.stop()
                    self.statusBar().showMessage(_("Stopped"), 2000)
                except Exception:
                    pass
                return

            if scheme in ("http", "https"):
                QtGui.QDesktopServices.openUrl(url)
                return

            p = url.toLocalFile()
            if p:
                self._open_image(p)
        except Exception:
            pass

    def _on_stop(self) -> None:
        """Stop LLM generation. NOP if not busy."""
        if not getattr(core, "status_busy", False):
            self._stop_btn.hide()
            return
        with core.interrupt_lock:
            core.interrupt_requested = True
        print("\n[INTERRUPT] " + _("Stop requested by user."))
        self._stop_btn.hide()

    def _on_auto_stop(self) -> None:
        """Stop auto-pilot mode from the GUI stop button."""
        with core.auto_pilot_exit_lock:
            core.auto_pilot_exit_requested = True
        print("\n[AUTO] " + _("Stop requested by user (GUI stop button)."))
        self._auto_stop_btn.hide()

    @QtCore.Slot(dict)
    def _on_sub_agent_job_notice(self, notice: dict[str, Any]) -> None:
        manager = getattr(core, "_sub_agent_job_manager", None)
        owner = getattr(core, "_sub_agent_job_owner", None)
        active = 0
        if manager is not None and owner is not None:
            try:
                active = manager.running_count(owner=owner)
            except Exception:
                pass
        self._jobs_btn.setText(_("Jobs") + (f" ({active})" if active else ""))
        event = str(notice.get("event") or "")
        if event in {"started", "finished"}:
            job_id = str(notice.get("job_id") or "")
            state = str(notice.get("state") or event)
            role = str(notice.get("agent_name") or "Sub-Agent")
            self.statusBar().showMessage(
                f"[JOB {job_id}] {role}: {state_label(state)}", 5000
            )

    @QtCore.Slot(object)
    def _on_job_confirmation_request(self, request: Any) -> None:
        if request.completed.is_set():
            return
        job_id = str(request.job_id)
        dialog = QtWidgets.QInputDialog(self)
        dialog.setWindowTitle(
            _("Background Job confirmation") + f" — {job_id} ({request.agent_name})"
        )
        dialog.setLabelText(str(request.message))
        dialog.setInputMode(QtWidgets.QInputDialog.TextInput)
        if request.is_password:
            dialog.setTextEchoMode(QtWidgets.QLineEdit.Password)
        dialog.setWindowModality(QtCore.Qt.NonModal)
        dialog.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)

        def finished(result: int) -> None:
            try:
                response = (
                    dialog.textValue() if result == QtWidgets.QDialog.Accepted else ""
                )
                request.respond(response)
            finally:
                self._job_confirmation_dialogs.pop(job_id, None)

        dialog.finished.connect(finished)
        self._job_confirmation_dialogs[job_id] = (dialog, request)
        dialog.open()

    @QtCore.Slot(str)
    def _on_job_confirmation_cancel(self, job_id: str) -> None:
        pending = self._job_confirmation_dialogs.get(str(job_id))
        if pending is not None:
            dialog, request = pending
            request.cancel()
            dialog.reject()

    def _show_sub_agent_jobs(self) -> None:
        manager = getattr(core, "_sub_agent_job_manager", None)
        owner = getattr(core, "_sub_agent_job_owner", None)
        if manager is None or owner is None:
            QtWidgets.QMessageBox.information(
                self, _("Background Jobs"), _("Job runtime is not available yet.")
            )
            return

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(_("Background Sub-Agent Jobs"))
        dialog.resize(720, 360)
        layout = QtWidgets.QVBoxLayout(dialog)
        jobs_list = QtWidgets.QListWidget(dialog)
        layout.addWidget(jobs_list)
        buttons = QtWidgets.QHBoxLayout()
        refresh_button = QtWidgets.QPushButton(_("Refresh"), dialog)
        details_button = QtWidgets.QPushButton(_("Details"), dialog)
        cancel_button = QtWidgets.QPushButton(_("Cancel selected"), dialog)
        close_button = QtWidgets.QPushButton(_("Close"), dialog)
        for button in (refresh_button, details_button, cancel_button, close_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        def refresh() -> None:
            jobs_list.clear()
            try:
                jobs = manager.summary(owner=owner)
            except Exception:
                jobs = []
            for job in jobs:
                label = (
                    f"{job.get('state', 'unknown'):12} "
                    f"{job.get('agent_name', 'Sub-Agent'):18} "
                    f"{job.get('job_id', '')}"
                )
                item = QtWidgets.QListWidgetItem(label)
                item.setData(QtCore.Qt.UserRole, job.get("job_id"))
                jobs_list.addItem(item)
            active = manager.running_count(owner=owner)
            self._jobs_btn.setText(_("Jobs") + (f" ({active})" if active else ""))

        def selected_job_id() -> str:
            item = jobs_list.currentItem()
            return str(item.data(QtCore.Qt.UserRole) or "") if item else ""

        def show_details() -> None:
            job_id = selected_job_id()
            if not job_id:
                return
            details = manager.get(owner=owner, job_id=job_id)
            QtWidgets.QMessageBox.information(
                dialog,
                _("Job details"),
                json.dumps(details, ensure_ascii=False, indent=2),
            )

        def cancel_selected() -> None:
            job_id = selected_job_id()
            if job_id:
                manager.cancel(owner=owner, job_id=job_id, reason="cancelled from GUI")
                refresh()

        refresh_button.clicked.connect(refresh)
        details_button.clicked.connect(show_details)
        cancel_button.clicked.connect(cancel_selected)
        close_button.clicked.connect(dialog.accept)
        refresh()
        dialog.exec()

    def _sync_pending_bar(self) -> None:
        """Show what was sent during the response and is not used yet."""
        waiting = pending_messages.PENDING.shown()
        self._pending_bar.setVisible(bool(waiting))
        if not waiting:
            return
        text, joins = waiting[-1]
        line = (
            _("Joins this response at its next step: %(text)s")
            if joins
            else _("Sent after this response: %(text)s")
        ) % {"text": text}
        if len(waiting) > 1:
            line += f" (+{len(waiting) - 1})"
        self._pending_label.setText(line)
        self._pending_label.setToolTip("\n".join(text for text, _joins in waiting))
        self._send_now_btn.setEnabled(bool(core.status_busy))
        self._next_turn_btn.setVisible(any(joins for _text, joins in waiting))

    def _send_in_next_turn(self) -> None:
        pending_messages.PENDING.wait_for_next_turn()
        self._sync_pending_bar()

    def _take_back_message(self) -> None:
        """Return the newest waiting message to the input area."""
        event = pending_messages.PENDING.take_back()
        self._sync_pending_bar()
        if event is None:
            return
        parts = [event["text"], self._input.toPlainText()]
        self._input.setPlainText("\n".join(part for part in parts if part.strip()))
        self._input.moveCursor(QtGui.QTextCursor.End)
        self._input.setFocus()
        self._on_files_dropped([*event["images"], *event["files"]])

    def _on_send(self):
        with core.human_ask_lock:
            active, q, is_password = (
                core.human_ask_active,
                core.human_ask_queue,
                core.human_ask_is_password,
            )

        if active and is_password and not self._pw_input.isVisible():
            text = self._input.toPlainText()
            self._input.clear()
            self._pw_input.setText(text)
            self._pw_input.setVisible(True)
            self._input.setVisible(False)
            self._pw_input.setFocus()
            return

        if self._pw_input.isVisible():
            text = self._pw_input.text()
            self._pw_input.clear()
        else:
            text = self._input.toPlainText()
            self._input.clear()

        if not text.strip() and (
            active or not (self._attached_images or self._attached_files)
        ):
            return

        self._scroll_output_to_end()

        sent_images = list(self._attached_images)
        sent_files = list(self._attached_files)
        video_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg"}
        sent_videos = [
            p for p in sent_files if os.path.splitext(str(p))[1].lower() in video_exts
        ]

        if active and q:
            is_pw = bool(is_password)
            try:
                display_log = "[SECRET]" if is_pw else text
                echo_user(display_log)
            except Exception:
                pass

            # Attachments cannot go with an answer: keep them for the next message.
            q.put(text)
            return
        else:
            is_command = text.strip().startswith(":") and not (
                sent_images or sent_files
            )
            # A message sent during a response is shown where it is used.
            waiting = (
                not is_command and not self._worker_finished and bool(core.status_busy)
            )
            if not waiting:
                try:
                    echo_user(text)
                except Exception:
                    pass

            if is_command:
                self._queue_command({"kind": "command", "text": text.strip()})
            elif not self._tell_if_not_running():
                forward_to_mesh(text)
                pending_messages.PENDING.send(
                    core.event_queue,
                    {
                        "kind": "gui_user",
                        "text": text,
                        "images": sent_images,
                        "videos": sent_videos,
                        "files": sent_files,
                    },
                    waiting=waiting,
                )
                self._sync_pending_bar()
                if sent_images:
                    self._sent_preview_seq += 1
                    preview_prefix = f"USER:{self._sent_preview_seq}"
                    for path in sent_images:
                        self._append_image_preview(path, preview_prefix)
            self._history.append(HistoryEntry(text, sent_images, sent_files))
            try:
                append_input_history(text)
            except Exception:
                pass

        self._attached_images.clear()
        self._attached_files.clear()
        self._thumbs.clear()
        self._hist_idx = -1

    def eventFilter(self, obj, event):
        if obj is self._input and event.type() == QtCore.QEvent.KeyPress:
            if event.modifiers() & QtCore.Qt.ControlModifier:
                if event.key() == QtCore.Qt.Key_Up and self._history:
                    self._hist_idx = (
                        (self._hist_idx - 1)
                        if self._hist_idx != -1
                        else (len(self._history) - 1)
                    )
                    self._restore_history()
                    return True
                elif event.key() == QtCore.Qt.Key_Down and self._hist_idx != -1:
                    self._hist_idx = (
                        (self._hist_idx + 1)
                        if self._hist_idx < len(self._history) - 1
                        else -1
                    )
                    self._restore_history()
                    return True
        return super().eventFilter(obj, event)

    @QtCore.Slot(dict)
    def _on_image_event(self, event: dict[str, Any]) -> None:
        """Materialize streamed image events and show them in the preview strip."""
        data = str(event.get("data_base64") or "")
        if not data:
            return
        if data.startswith("data:") and "," in data:
            header, data = data.split(",", 1)
            mime = header[5:].split(";", 1)[0] or event.get("mime") or "image/png"
        else:
            mime = event.get("mime") or "image/png"
        try:
            raw = base64.b64decode(data, validate=False)
            ext = {
                "image/jpeg": "jpg",
                "image/webp": "webp",
            }.get(str(mime), "png")
            directory = get_state_dir() / "gui_stream_previews"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{uuid.uuid4().hex}.{ext}"
            path.write_bytes(raw)
            self._append_image_preview(str(path), "STREAM")
        except Exception:
            return

    def _on_history_bootstrap(self, entries: list[str]) -> None:
        known = {entry.text for entry in self._history}
        for text in entries:
            if text not in known:
                known.add(text)
                self._history.append(HistoryEntry(text, [], []))

    def _load_history_from_file(self) -> None:
        # Repeated prompts are listed once, where they were last used.
        latest = dict.fromkeys(reversed(load_input_history()))
        self._history.extend(HistoryEntry(text, [], []) for text in reversed(latest))

    def _restore_history(self):
        self._thumbs.clear()
        self._known_image_paths.clear()
        self._known_image_preview_paths.clear()
        self._known_file_paths.clear()
        if self._hist_idx == -1:
            self._input.clear()
            self._attached_images = []
            self._attached_files = []
        else:
            ent = self._history[self._hist_idx]
            self._input.setPlainText(ent.text)
            self._attached_images = list(ent.images)
            self._attached_files = list(ent.files)
            for i, p in enumerate(ent.images):
                if p and os.path.exists(p):
                    self._add_thumb(p, f"HIST:{self._hist_idx}:{i}")
            for i, p in enumerate(ent.files):
                if p and os.path.exists(p):
                    self._add_file_item(p, f"HIST:{self._hist_idx}:{i}")

    def _show_pending_timer_notice(self, notice_lines: list[str]) -> None:
        """Surface the shutdown timer notice in the GUI before closing.

        stdout is redirected to the log buffer, which the 200 ms
        monitor timer paints into the output pane; closeEvent runs
        synchronously and the window closes right after, so the
        notice printed by stop_background_scheduler() would never be
        seen. Flush it into the pane and block on a dialog instead.
        """
        try:
            self._update_ui_from_log()
        except Exception:
            pass
        try:
            QtWidgets.QMessageBox.warning(
                self, notice_lines[0], "\n".join(notice_lines)
            )
        except Exception:
            pass

    def closeEvent(self, event):
        self._worker.stop()
        for job_id in list(self._job_confirmation_dialogs):
            self._on_job_confirmation_cancel(job_id)
        notice_lines: list[str] = []
        try:
            notice_lines = stop_background_scheduler() or []
        except Exception:
            notice_lines = []
        if notice_lines:
            self._show_pending_timer_notice(notice_lines)
        self._thread.quit()
        self._thread.wait(2000)
        try:
            from .sub_agent_jobs import shutdown_gui_job_runtime

            shutdown_gui_job_runtime(core)
        except Exception:
            pass
        super().closeEvent(event)
