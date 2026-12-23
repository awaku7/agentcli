"""GUI widgets (split from scheckgui.py)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets
from ..i18n import _
from ..runtime.output_kind import current_output_kind
from .log_buffer import LogBuffer
from .state import _log_lock


def _gui_norm_path(p: Any) -> str:
    if not isinstance(p, str):
        return ""
    s = p.strip()
    if not s:
        return ""
    try:
        return str(Path(s).expanduser().resolve())
    except Exception:
        return s


class RedirectToLog:
    def __init__(self, buffer: "io.StringIO", original_stream):
        self.buffer = buffer
        self.original_stream = original_stream

    def write(self, data: str):
        try:
            with _log_lock:
                if isinstance(self.buffer, LogBuffer):
                    self.buffer.write_kind(data, current_output_kind())
                else:
                    self.buffer.write(data)
        except Exception:
            pass

    def flush(self):
        return


class UsageLabel(QtWidgets.QLabel):
    """Token counts: the full text where it fits, otherwise the narrow one."""

    def __init__(self) -> None:
        super().__init__("")
        self.setObjectName("usageLabel")
        # Long text must not force the window wider.
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self._full = self._narrow = ""

    def set_usage(self, full: str, narrow: str) -> None:
        self._full, self._narrow = full, narrow
        self.setToolTip(full)
        self._choose_text()

    def _choose_text(self) -> None:
        fits = self.fontMetrics().horizontalAdvance(self._full) <= self.width()
        self.setText(self._full if fits else self._narrow)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._choose_text()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.FontChange:
            self._choose_text()


class DropInput(QtWidgets.QPlainTextEdit):
    sig_files_dropped = QtCore.Signal(list)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setAcceptDrops(True)
        self.setLineWrapMode(QtWidgets.QPlainTextEdit.WidgetWidth)
        self.setWordWrapMode(QtGui.QTextOption.WordWrap)
        self.setPlaceholderText(_("Drop files/images here"))
        self.setMinimumHeight(120)

    def dragEnterEvent(self, e):
        e.acceptProposedAction() if e.mimeData().hasUrls() else e.ignore()

    def dropEvent(self, e):
        ps = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if ps:
            self.sig_files_dropped.emit(ps)
            e.acceptProposedAction()


class DropOutput(QtWidgets.QTextBrowser):
    sig_files_dropped = QtCore.Signal(list)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setAcceptDrops(True)
        self.setLineWrapMode(QtWidgets.QTextEdit.WidgetWidth)
        self.setWordWrapMode(QtGui.QTextOption.WordWrap)

    def dragEnterEvent(self, e):
        e.acceptProposedAction() if e.mimeData().hasUrls() else e.ignore()

    def dropEvent(self, e):
        ps = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if ps:
            self.sig_files_dropped.emit(ps)
            e.acceptProposedAction()

    def contextMenuEvent(self, e):
        menu = self.createStandardContextMenu()
        try:
            href = self.anchorAt(e.pos())
            if href:
                url = QtCore.QUrl(href)
                scheme = (url.scheme() or "").lower()
                if scheme in ("file", "http", "https", "uag-download"):
                    menu.addSeparator()
                    act = menu.addAction(_("Download"))

                    def _do_download():
                        try:
                            win = self.window()
                            handler = getattr(win, "_handle_output_anchor", None)
                            if handler is None:
                                return
                            if (
                                scheme in ("file", "http", "https")
                                and not url.fragment()
                            ):
                                dl = QtCore.QUrl(url)
                                dl.setFragment("download")
                                handler(dl)
                            else:
                                handler(url)
                        except Exception:
                            pass

                    act.triggered.connect(_do_download)
        except Exception:
            pass
        menu.exec(e.globalPos())
        menu.deleteLater()


class DropThumbs(QtWidgets.QListWidget):
    sig_files_dropped = QtCore.Signal(list)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        ps = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if ps:
            self.sig_files_dropped.emit(ps)
            e.acceptProposedAction()
        else:
            e.ignore()
