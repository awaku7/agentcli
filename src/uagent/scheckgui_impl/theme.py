"""GUI theme constants (split from scheckgui.py)."""

from __future__ import annotations

import sys

from PySide6 import QtCore, QtGui, QtWidgets

from ..i18n import detect_lang
from .fonts import text_font_families


def _is_high_contrast() -> bool:
    """Detect Windows high contrast mode (or equivalent accessibility setting)."""
    # Windows: use SystemParametersInfo SPI_GETHIGHCONTRAST
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class HIGHCONTRASTW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("dwFlags", wintypes.DWORD),
                    ("lpszDefaultScheme", wintypes.LPWSTR),
                ]

            hc = HIGHCONTRASTW()
            hc.cbSize = ctypes.sizeof(HIGHCONTRASTW)
            SPI_GETHIGHCONTRAST = 0x0042
            if ctypes.windll.user32.SystemParametersInfoW(
                SPI_GETHIGHCONTRAST,
                ctypes.sizeof(HIGHCONTRASTW),
                ctypes.byref(hc),
                0,
            ):
                HCF_HIGHCONTRASTON = 0x00000001
                if (hc.dwFlags & HCF_HIGHCONTRASTON) != 0:
                    return True
        except Exception:
            pass

    # Qt 6.10+ reports the preference on every platform. Palette contrast is no
    # substitute: ordinary black on near-white is as strong as a contrast theme.
    try:
        # Keep style_hints referenced: dropping its wrapper also invalidates the
        # accessibility object it owns.
        style_hints = QtGui.QGuiApplication.styleHints()
        preference = style_hints.accessibility().contrastPreference()
        return preference == QtCore.Qt.ContrastPreference.HighContrast
    except Exception:
        return False


def _is_dark_palette() -> bool:
    """Tell whether the system palette puts light text on a dark window."""
    palette = QtWidgets.QApplication.palette()
    window = palette.color(QtGui.QPalette.Window)
    text = palette.color(QtGui.QPalette.WindowText)
    return window.lightness() < text.lightness()


def should_use_stylesheet() -> bool:
    """The stylesheet is light only, so dark and high-contrast systems keep theirs."""
    return not _is_high_contrast() and not _is_dark_palette()


def text_font(point_size: int) -> QtGui.QFont:
    """Return the font for the interface and for prose in the output pane."""
    font = QtGui.QFont()
    # Only available families, so that the font differs, and Qt applies it, once a
    # download has added one.
    families = [
        family
        for family in text_font_families(detect_lang())
        if QtGui.QFontDatabase.hasFamily(family)
    ]
    if families:
        font.setFamilies(families)
    font.setPointSize(point_size)
    return font


_GUI_STYLESHEET = """
    QMainWindow {
        background-color: #f6f6f3;
    }
    QPlainTextEdit, QTextBrowser {
        background-color: #ffffff;
        border: 1px solid #d5d9d4;
        border-radius: 6px;
        padding: 8px;
        selection-background-color: #2f6f73;
        selection-color: #ffffff;
    }
    QPlainTextEdit:focus, QTextBrowser:focus {
        border-color: #2f6f73;
    }
    QPushButton {
        background-color: #2f6f73;
        color: white;
        border: none;
        border-radius: 6px;
        padding: 6px 16px;
        font-weight: 600;
        min-height: 24px;
    }
    QPushButton:hover {
        background-color: #285f63;
    }
    QPushButton:pressed {
        background-color: #214f52;
    }
    QPushButton:disabled {
        background-color: #a9c4c5;
        color: #f6f6f3;
    }
    QLineEdit {
        border: 1px solid #d5d9d4;
        border-radius: 6px;
        padding: 6px 10px;
        selection-background-color: #2f6f73;
        selection-color: #ffffff;
    }
    QLineEdit:focus {
        border-color: #2f6f73;
    }
    QListWidget {
        background-color: #f6f6f3;
        border: 1px solid #dfe2de;
        border-radius: 6px;
        padding: 4px;
    }
    QStatusBar {
        background-color: #ecede9;
        border-top: 1px solid #dfe2de;
        padding: 2px 8px;
        font-size: 11px;
        color: #5c6466;
    }
    QMenuBar {
        background-color: #f6f6f3;
        border-bottom: 1px solid #dfe2de;
        padding: 2px;
    }
    QMenuBar::item {
        padding: 6px 16px;
        border-radius: 4px;
    }
    QMenuBar::item:selected {
        background-color: #dfe2de;
    }
    QMenu {
        background-color: #ffffff;
        border: 1px solid #dfe2de;
        border-radius: 6px;
        padding: 4px;
    }
    QMenu::item {
        padding: 6px 24px;
        border-radius: 4px;
    }
    QMenu::item:selected {
        background-color: #2f6f73;
        color: white;
    }
    QLabel {
        color: #3a4244;
    }
    QToolButton {
        color: #5c6466;
        background-color: transparent;
        border: none;
        border-radius: 6px;
        padding: 4px 8px;
        font-size: 15px;
    }
    QToolButton:hover {
        background-color: #ecede9;
    }
    QToolButton:disabled {
        color: #b9bfba;
    }
    QToolButton::menu-indicator {
        image: none;
    }
    #attachButton {
        color: #2f6f73;
        background-color: #ffffff;
        border: 1px solid #d5d9d4;
        font-size: 18px;
        padding: 5px 0;
    }
    #attachButton:hover {
        background-color: #ecede9;
    }
    #sidebar {
        background-color: #ffffff;
        border-right: 1px solid #dfe2de;
    }
    #sidebarHeading {
        color: #5c6466;
        font-weight: 700;
    }
    #headerBar {
        background-color: #ffffff;
        border: 1px solid #dfe2de;
        border-radius: 10px;
    }
    #workdirLabel {
        color: #2f6f73;
    }
    #statusPill {
        color: #047857;
        background-color: #d1fae5;
        border-radius: 9px;
        padding: 2px 10px;
        font-weight: 600;
    }
    #statusPill[busy="true"] {
        color: #b91c1c;
        background-color: #fee2e2;
    }
    #sessionList {
        background-color: #ffffff;
        border: none;
        padding: 0;
    }
    #sessionList::item {
        color: #24292b;
        border-radius: 8px;
    }
    #sessionList::item:hover {
        background-color: #ecede9;
    }
    #sessionList::item:selected {
        background-color: #dcebea;
    }
    #newSession {
        color: #2f6f73;
        background-color: #dcebea;
        border: 1px solid #2f6f73;
        border-radius: 8px;
        padding: 6px 12px;
        text-align: left;
    }
    #newSession:hover {
        background-color: #cbe0df;
    }
    #commandButton {
        color: #5c6466;
        background-color: #f6f6f3;
        border: 1px solid #dfe2de;
        border-radius: 8px;
        padding: 6px 8px;
        text-align: left;
    }
    #commandButton:hover {
        color: #24292b;
        background-color: #ecede9;
    }
"""
