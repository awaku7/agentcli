"""Left sidebar of the GUI: past sessions and command buttons.

The arrangement follows the Web UI's sidebar.
"""

from __future__ import annotations

import os
from typing import Any, Callable

from PySide6 import QtCore, QtGui, QtWidgets

from ..i18n import _
from .session_data import SessionItem, list_commands, list_session_items

_ID_ROLE = QtCore.Qt.UserRole
_ITEM_ROLE = QtCore.Qt.UserRole + 1


class _SessionDelegate(QtWidgets.QStyledItemDelegate):
    """Draw a title over a smaller, dimmed line, each shortened on its own."""

    _MARGIN = 9

    def _meta_font(self, font: QtGui.QFont) -> QtGui.QFont:
        small = QtGui.QFont(font)
        small.setBold(False)
        small.setPointSizeF(max(7.0, font.pointSizeF() * 0.85))
        return small

    def sizeHint(self, option, index):
        self.initStyleOption(option, index)
        height = (
            QtGui.QFontMetrics(option.font).height()
            + QtGui.QFontMetrics(self._meta_font(option.font)).height()
            + 2 * self._MARGIN
        )
        return QtCore.QSize(0, height)

    def paint(self, painter, option, index):
        self.initStyleOption(option, index)
        # Not option.text: Qt has replaced its line break there.
        title, _separator, meta = str(index.data()).partition("\n")
        option.text = ""
        text_role = QtGui.QPalette.Text
        dimmed = 0.65
        if QtWidgets.QApplication.instance().styleSheet():
            style = option.widget.style()
            style.drawControl(
                QtWidgets.QStyle.CE_ItemViewItem, option, painter, option.widget
            )
        else:
            # High contrast has no stylesheet. Fill the row here, so that its
            # background always belongs to the text colour drawn on it.
            dimmed = 1.0
            if option.state & QtWidgets.QStyle.State_Selected:
                text_role = QtGui.QPalette.HighlightedText
                painter.fillRect(
                    option.rect, option.palette.brush(QtGui.QPalette.Highlight)
                )
            if option.state & QtWidgets.QStyle.State_HasFocus:
                painter.save()
                painter.setPen(
                    QtGui.QPen(option.palette.color(text_role), 1, QtCore.Qt.DotLine)
                )
                painter.drawRect(option.rect.adjusted(2, 2, -3, -3))
                painter.restore()
        area = option.rect.adjusted(
            self._MARGIN, self._MARGIN, -self._MARGIN, -self._MARGIN
        )
        color = QtGui.QColor(option.palette.color(text_role))
        painter.save()
        for text, font, alignment, opacity in (
            (title, option.font, QtCore.Qt.AlignTop, 1.0),
            (meta, self._meta_font(option.font), QtCore.Qt.AlignBottom, dimmed),
        ):
            color.setAlphaF(opacity)
            painter.setPen(color)
            painter.setFont(font)
            shown = QtGui.QFontMetrics(font).elidedText(
                text, QtCore.Qt.ElideRight, area.width()
            )
            painter.drawText(area, alignment | QtCore.Qt.AlignLeading, shown)
        painter.restore()


class Sidebar(QtWidgets.QWidget):
    sig_new = QtCore.Signal()
    sig_resume = QtCore.Signal(str)
    sig_export = QtCore.Signal(str, str)  # session id, title
    sig_delete = QtCore.Signal(str)

    def __init__(self, get_store: Callable[[], Any], parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        self.setMinimumWidth(220)
        self._get_store = get_store
        self._current_id = ""

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.new_button = QtWidgets.QPushButton("+  " + _("New session"))
        self.new_button.setObjectName("newSession")
        self.new_button.setShortcut(QtGui.QKeySequence.New)
        self.new_button.setToolTip(
            QtGui.QKeySequence(QtGui.QKeySequence.New).toString(
                QtGui.QKeySequence.NativeText
            )
        )
        self.new_button.clicked.connect(lambda: self.sig_new.emit())
        layout.addWidget(self.new_button)

        heading = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel(_("Session history"))
        title.setObjectName("sidebarHeading")
        heading.addWidget(title, 1)
        refresh = QtWidgets.QToolButton()
        refresh.setText("↻")
        refresh.setToolTip(_("Refresh"))
        refresh.clicked.connect(self.refresh)
        heading.addWidget(refresh)
        layout.addLayout(heading)

        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(_("Search sessions"))
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.all_folders = QtWidgets.QCheckBox(_("All folders"))
        layout.addWidget(self.all_folders)

        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("sessionList")
        self.list.setItemDelegate(_SessionDelegate(self.list))
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._show_menu)
        self.list.itemActivated.connect(self._resume_selected)
        self.list.currentItemChanged.connect(self._update_actions)
        layout.addWidget(self.list, 1)
        self.message = QtWidgets.QLabel()
        self.message.setWordWrap(True)
        self.message.setAlignment(QtCore.Qt.AlignCenter)
        layout.addWidget(self.message)

        self._menu = QtWidgets.QMenu(self)
        self.resume_action = self._menu.addAction(_("Resume"))
        self.resume_action.triggered.connect(self._resume_selected)
        self.export_action = self._menu.addAction(_("Export as PDF"))
        self.export_action.triggered.connect(self._export_selected)
        self._menu.addSeparator()
        self.delete_action = self._menu.addAction(_("Delete session"))
        self.delete_action.triggered.connect(self._delete_selected)

        actions = QtWidgets.QHBoxLayout()
        self._resume_btn = QtWidgets.QPushButton(_("Resume"))
        self._resume_btn.clicked.connect(self._resume_selected)
        actions.addWidget(self._resume_btn, 1)
        self._more_btn = QtWidgets.QToolButton()
        self._more_btn.setText("⋯")
        self._more_btn.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self._more_btn.setMenu(self._menu)
        actions.addWidget(self._more_btn)
        layout.addLayout(actions)

        self._commands = QtWidgets.QGridLayout()
        self._commands.setSpacing(6)
        layout.addLayout(self._commands)

        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _text: self._search_timer.start())
        self.all_folders.toggled.connect(lambda _checked: self.refresh())
        self._update_actions()

    def add_command_button(
        self, text: str, handler: Callable[[], None] | None = None
    ) -> QtWidgets.QPushButton:
        """Add one button to the two-column command area at the bottom."""
        button = QtWidgets.QPushButton(text)
        button.setObjectName("commandButton")
        if handler is not None:
            button.clicked.connect(lambda: handler())
        index = self._commands.count()
        self._commands.addWidget(button, index // 2, index % 2)
        return button

    def refresh(self, current_id: str | None = None) -> None:
        if isinstance(current_id, str):
            self._current_id = current_id
        selected = self._selected_id()
        items: list[SessionItem] = []
        message = ""
        store = self._get_store()
        if store is None:
            message = _("Session storage is not enabled.")
        else:
            try:
                items = list_session_items(
                    store,
                    query=self.search.text().strip(),
                    workdir=None if self.all_folders.isChecked() else os.getcwd(),
                )
                message = "" if items else _("No sessions yet")
            except Exception as exc:
                message = f"{_('Could not load session history')}: {exc}"
        self.message.setText(message)
        self.message.setVisible(bool(message))

        self.list.clear()
        for item in items:
            row = QtWidgets.QListWidgetItem(f"{item.title}\n{item.meta}")
            row.setData(_ID_ROLE, item.session_id)
            row.setData(_ITEM_ROLE, item.title)
            row.setToolTip("\n".join(filter(None, (item.title, item.folder))))
            if item.session_id == self._current_id:
                font = row.font()
                font.setBold(True)
                row.setFont(font)
            self.list.addItem(row)
            if item.session_id == selected:
                self.list.setCurrentItem(row)
        self._update_actions()

    def _selected_id(self) -> str:
        row = self.list.currentItem()
        return str(row.data(_ID_ROLE)) if row else ""

    def _update_actions(self, *_args: Any) -> None:
        selected = self._selected_id()
        other = bool(selected) and selected != self._current_id
        self.resume_action.setEnabled(other)
        self._resume_btn.setEnabled(other)
        self.delete_action.setEnabled(other)
        self.export_action.setEnabled(bool(selected))
        self._more_btn.setEnabled(bool(selected))

    def _show_menu(self, position: QtCore.QPoint) -> None:
        if self.list.itemAt(position) is not None:
            self._menu.exec(self.list.viewport().mapToGlobal(position))

    def _resume_selected(self, *_args: Any) -> None:
        if self.resume_action.isEnabled():
            self.sig_resume.emit(self._selected_id())

    def _export_selected(self) -> None:
        row = self.list.currentItem()
        if row is not None:
            self.sig_export.emit(self._selected_id(), str(row.data(_ITEM_ROLE)))

    def _delete_selected(self) -> None:
        if self.delete_action.isEnabled():
            self.sig_delete.emit(self._selected_id())


def _add_buttons(dialog: QtWidgets.QDialog, layout: QtWidgets.QLayout) -> Any:
    buttons = QtWidgets.QDialogButtonBox(
        QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return buttons


class PdfOptionsDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("Export as PDF"))
        layout = QtWidgets.QVBoxLayout(self)
        newest = QtWidgets.QHBoxLayout()
        self.newest = QtWidgets.QRadioButton(_("Newest messages"))
        self.newest.setChecked(True)
        self.count = QtWidgets.QSpinBox()
        self.count.setRange(1, 1_000_000)
        self.count.setValue(500)
        self.newest.toggled.connect(self.count.setEnabled)
        newest.addWidget(self.newest)
        newest.addWidget(self.count, 1)
        layout.addLayout(newest)
        self.all = QtWidgets.QRadioButton(_("All messages"))
        layout.addWidget(self.all)
        self.full = QtWidgets.QCheckBox(
            _("Include system prompts and full tool results")
        )
        layout.addWidget(self.full)
        _add_buttons(self, layout)

    def options(self) -> dict[str, Any]:
        return {
            "max_messages": 0 if self.all.isChecked() else self.count.value(),
            "full": self.full.isChecked(),
        }


class AutoPilotDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("Auto-pilot"))
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel(_("Goal")))
        self.goal = QtWidgets.QPlainTextEdit()
        layout.addWidget(self.goal)
        rounds = QtWidgets.QHBoxLayout()
        rounds.addWidget(QtWidgets.QLabel(_("Max rounds")))
        self.rounds = QtWidgets.QSpinBox()
        self.rounds.setRange(1, 30)
        self.rounds.setValue(10)
        rounds.addWidget(self.rounds, 1)
        layout.addLayout(rounds)
        ok = _add_buttons(self, layout).button(QtWidgets.QDialogButtonBox.Ok)
        ok.setEnabled(False)
        self.goal.textChanged.connect(lambda: ok.setEnabled(bool(self.command())))

    def command(self) -> str:
        """Return the ``:auto`` command, or "" without a goal."""
        goal = " ".join(self.goal.toPlainText().split())
        return f":auto {goal} --max-rounds {self.rounds.value()}" if goal else ""


class CommandDialog(QtWidgets.QDialog):
    """Pick a command; the caller puts it into the input field."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("Select a command"))
        self.resize(560, 460)
        layout = QtWidgets.QVBoxLayout(self)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(_("Search commands"))
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.list = QtWidgets.QListWidget()
        self.list.setWordWrap(True)
        for name, summary, usage in list_commands():
            row = QtWidgets.QListWidgetItem(
                "\n".join(filter(None, (f":{name}  {summary}".rstrip(), usage)))
            )
            row.setData(_ID_ROLE, name)
            self.list.addItem(row)
        self.list.itemActivated.connect(lambda _row: self.accept())
        layout.addWidget(self.list, 1)
        _add_buttons(self, layout)
        self._filter("")

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        first = None
        for index in range(self.list.count()):
            row = self.list.item(index)
            hidden = needle not in row.text().casefold()
            row.setHidden(hidden)
            if first is None and not hidden:
                first = row
        self.list.setCurrentItem(first)

    def command(self) -> str:
        row = self.list.currentItem()
        return f":{row.data(_ID_ROLE)} " if row else ""
