"""Fonts and colours applied to the GUI (split from scheckgui.py)."""

from __future__ import annotations

import sys

from PySide6 import QtCore, QtGui, QtWidgets

from ..i18n import detect_lang
from .colors import DARK, LIGHT, Colors
from .fonts import is_italic_only, text_font_families

_current = LIGHT
_GUI_STYLESHEET = LIGHT.stylesheet()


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


def system_is_dark() -> bool:
    """Tell whether the system asks for light text on dark windows."""
    style_hints = QtGui.QGuiApplication.styleHints()
    scheme = style_hints.colorScheme()
    if scheme != QtCore.Qt.ColorScheme.Unknown:
        return scheme == QtCore.Qt.ColorScheme.Dark
    # Some Linux desktops only tell through their colours.
    palette = QtWidgets.QApplication.palette()
    window = palette.color(QtGui.QPalette.Window)
    text = palette.color(QtGui.QPalette.WindowText)
    return window.lightness() < text.lightness()


def current() -> Colors:
    """Return the colours in use."""
    return _current


def _palette(colors: Colors) -> QtGui.QPalette:
    """Colours for everything the stylesheet leaves to the platform style."""
    palette = QtGui.QPalette(QtGui.QColor(colors.window))
    roles = QtGui.QPalette
    for role, color in (
        (roles.Window, colors.window),
        (roles.WindowText, colors.text),
        (roles.Base, colors.surface),
        (roles.AlternateBase, colors.window),
        (roles.Text, colors.text),
        (roles.Button, colors.hover),
        (roles.ButtonText, colors.text),
        (roles.ToolTipBase, colors.surface),
        (roles.ToolTipText, colors.text),
        (roles.PlaceholderText, colors.hint),
        (roles.Highlight, colors.button),
        (roles.HighlightedText, "#ffffff"),
        (roles.Accent, colors.accent),
        (roles.Link, colors.accent),
        (roles.LinkVisited, colors.accent),
    ):
        palette.setColor(role, QtGui.QColor(color))
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        palette.setColor(roles.Disabled, role, QtGui.QColor(colors.disabled))
    return palette


def apply_theme(app: QtWidgets.QApplication, mode: str) -> Colors:
    """Colour the application for ``mode``, one of ``colors.MODES``.

    High-contrast systems keep their own colours, whatever the mode.
    """
    global _current
    contrast = _is_high_contrast()
    scheme = {
        "light": QtCore.Qt.ColorScheme.Light,
        "dark": QtCore.Qt.ColorScheme.Dark,
    }.get("system" if contrast else mode, QtCore.Qt.ColorScheme.Unknown)
    # Also colours what the system draws, such as the title bar.
    style_hints = QtGui.QGuiApplication.styleHints()
    style_hints.setColorScheme(scheme)
    app.setPalette(QtGui.QPalette())  # back to the system's, to read it
    if scheme == QtCore.Qt.ColorScheme.Unknown:
        dark = system_is_dark()
    else:
        dark = scheme == QtCore.Qt.ColorScheme.Dark
    _current = DARK if dark else LIGHT
    if contrast:
        app.setStyleSheet("")
    else:
        palette = _palette(_current)
        app.setPalette(palette)
        if dark:
            # Qt's own style draws these boxes with hardly any outline.
            palette.setColor(QtGui.QPalette.Base, QtGui.QColor(_current.check_box))
            app.setPalette(palette, "QCheckBox")
            app.setPalette(palette, "QRadioButton")
        app.setStyleSheet(_current.stylesheet())
    return _current


def text_families() -> list[str]:
    """Return the preferred text families, without those that only have italics."""
    return [
        family
        for family in text_font_families(detect_lang())
        if not is_italic_only(QtGui.QFontDatabase, family)
    ]


def text_font(point_size: int) -> QtGui.QFont:
    """Return the font for the interface and for prose in the output pane."""
    font = QtGui.QFont()
    # Only available families, so that the font differs, and Qt applies it, once a
    # download has added one.
    families = [
        family for family in text_families() if QtGui.QFontDatabase.hasFamily(family)
    ]
    if families:
        font.setFamilies(families)
    font.setPointSize(point_size)
    return font
