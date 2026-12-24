"""Register downloaded Noto fonts with Qt and fetch the missing ones."""

from __future__ import annotations

import threading
from typing import Callable

from PySide6 import QtCore, QtGui, QtWidgets

from .._pip_auto import _install_policy
from ..i18n import _, detect_lang
from .font_files import FontFile, download_font, missing_fonts
from .fonts import EMOJI_FONT, is_italic_only


def draws_colour_emoji(family: str) -> bool:
    """Tell whether this Qt can draw the colour glyphs of an emoji font.

    Support depends on the platform's font engine; without it the glyphs are blank.
    """
    image = QtGui.QImage(48, 48, QtGui.QImage.Format_ARGB32)
    image.fill(QtCore.Qt.white)
    font = QtGui.QFont(family)
    font.setPixelSize(32)
    font.setStyleStrategy(QtGui.QFont.NoFontMerging)
    painter = QtGui.QPainter(image)
    painter.setFont(font)
    painter.drawText(image.rect(), QtCore.Qt.AlignCenter, "\U0001f600")
    painter.end()
    return any(
        image.pixelColor(x, y).saturation() > 60
        for x in range(0, 48, 3)
        for y in range(0, 48, 3)
    )


def use_noto_emoji() -> None:
    """Draw emoji with Noto Color Emoji when it is available (Qt 6.9+).

    Set apart from the text families: emoji fonts also contain digits, which must
    keep coming from the text font.
    """
    try:
        if QtGui.QFontDatabase.hasFamily(EMOJI_FONT) and draws_colour_emoji(EMOJI_FONT):
            QtGui.QFontDatabase.setApplicationEmojiFontFamilies([EMOJI_FONT])
    except AttributeError:
        pass


def load_cached_fonts() -> list[FontFile]:
    """Register fonts downloaded earlier and return those still to be fetched.

    Call before choosing the application font.
    """
    installed = [
        family
        for family in QtGui.QFontDatabase.families()
        if not (
            family.startswith("Noto Sans")
            and is_italic_only(QtGui.QFontDatabase, family)
        )
    ]
    needed = missing_fonts(detect_lang(), installed)
    for font in needed:
        if font.is_cached():
            QtGui.QFontDatabase.addApplicationFont(str(font.path))
    use_noto_emoji()
    return [font for font in needed if not font.is_cached()]


class FontDownloader(QtCore.QObject):
    """Download missing fonts in the background, then apply them."""

    _sig_finished = QtCore.Signal(list, str)

    def __init__(self, window: QtWidgets.QMainWindow, apply_fonts: Callable[[], None]):
        super().__init__(window)
        self._window = window
        self._apply_fonts = apply_fonts
        self._sig_finished.connect(self._on_finished)

    def start(self, fonts: list[FontFile]) -> None:
        policy = _install_policy()
        if policy == "off" or not fonts:
            return
        if policy == "prompt":
            size = round(sum(font.size for font in fonts) / 1_000_000)
            question = _("Download the Noto fonts for the interface (%(size)s MB)?")
            answer = QtWidgets.QMessageBox.question(
                self._window, "Noto Sans", question % {"size": size}
            )
            if answer != QtWidgets.QMessageBox.Yes:
                return
        self._window.statusBar().showMessage(_("Downloading fonts..."))
        threading.Thread(
            target=self._work, args=(fonts,), name="gui-font-download", daemon=True
        ).start()

    def _work(self, fonts: list[FontFile]) -> None:
        paths: list[str] = []
        error = ""
        for font in fonts:
            try:
                paths.append(str(download_font(font)))
            except Exception as exc:
                error = str(exc)
        try:
            self._sig_finished.emit(paths, error)
        except RuntimeError:
            pass  # the window was closed meanwhile

    @QtCore.Slot(list, str)
    def _on_finished(self, paths: list[str], error: str) -> None:
        self._window.statusBar().clearMessage()
        for path in paths:
            QtGui.QFontDatabase.addApplicationFont(path)
        if paths:
            use_noto_emoji()
            self._apply_fonts()
        if error:
            print(
                "[WARN] " + _("Could not download the fonts: %(err)s") % {"err": error}
            )
