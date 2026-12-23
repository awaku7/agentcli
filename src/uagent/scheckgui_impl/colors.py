"""Light and dark colours of the GUI. Free of Qt for testing."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from string import Template

MODES = ("system", "light", "dark")


@dataclass(frozen=True)
class Colors:
    dark: bool
    window: str
    surface: str
    field_border: str
    border: str
    hover: str
    accent: str
    button: str
    button_hover: str
    button_pressed: str
    button_off: str
    button_off_text: str
    text: str
    label: str
    muted: str
    disabled: str
    hint: str
    tint: str
    tint_hover: str
    idle: str
    idle_back: str
    busy: str
    busy_back: str
    check_box: str

    def stylesheet(self) -> str:
        return _STYLESHEET.substitute(asdict(self))

    def log(self, color: str) -> str:
        """Return the variant of a log colour, given as for light, that suits."""
        return _DARK_LOG.get(color, color) if self.dark else color

    def recolored(self, color: str) -> str:
        """Translate the log colour of text that was written in the other theme."""
        return (_DARK_LOG if self.dark else _LIGHT_LOG).get(color, color)


LIGHT = Colors(
    dark=False,
    window="#f6f6f3",
    surface="#ffffff",
    field_border="#d5d9d4",
    border="#dfe2de",
    hover="#ecede9",
    accent="#2f6f73",
    button="#2f6f73",
    button_hover="#285f63",
    button_pressed="#214f52",
    button_off="#a9c4c5",
    button_off_text="#f6f6f3",
    text="#24292b",
    label="#3a4244",
    muted="#5c6466",
    disabled="#b9bfba",
    hint="#6b7280",
    tint="#dcebea",
    tint_hover="#cbe0df",
    idle="#047857",
    idle_back="#d1fae5",
    busy="#b91c1c",
    busy_back="#fee2e2",
    check_box="#ffffff",
)
DARK = Colors(
    dark=True,
    window="#1b1f20",
    surface="#232829",
    field_border="#424a4b",
    border="#363d3e",
    hover="#2f3637",
    accent="#7fb9bd",
    button="#2f6f73",
    button_hover="#38807f",
    button_pressed="#285f63",
    button_off="#2b3f40",
    button_off_text="#7f9293",
    text="#e4e7e4",
    label="#cdd2cf",
    muted="#a9b1b1",
    disabled="#616b6b",
    hint="#9ca3af",
    tint="#26403f",
    tint_hover="#2f4e4d",
    idle="#6ee7b7",
    idle_back="#143c30",
    busy="#fca5a5",
    busy_back="#4c2020",
    check_box="#4d5859",
)

# Log text keeps the colour it was written in, so each pair must be reversible.
_DARK_LOG = {
    "#dc2626": "#f0857b",
    "#16a34a": "#6fce8c",
    "#ca8a04": "#e3bd53",
    "#2f6f73": "#7fb9bd",
    "#a855f7": "#c99bf5",
    "#0891b2": "#5fc4dc",
    "#6b7280": "#9ca3af",
}
_LIGHT_LOG = {dark: light for light, dark in _DARK_LOG.items()}

_STYLESHEET = Template("""
    QMainWindow {
        background-color: $window;
    }
    QPlainTextEdit, QTextBrowser {
        background-color: $surface;
        border: 1px solid $field_border;
        border-radius: 6px;
        padding: 8px;
        selection-background-color: $button;
        selection-color: white;
    }
    QPlainTextEdit:focus, QTextBrowser:focus {
        border-color: $accent;
    }
    QPushButton {
        background-color: $button;
        color: white;
        border: none;
        border-radius: 6px;
        padding: 6px 16px;
        font-weight: 600;
        min-height: 24px;
    }
    QPushButton:hover {
        background-color: $button_hover;
    }
    QPushButton:pressed {
        background-color: $button_pressed;
    }
    QPushButton:disabled {
        background-color: $button_off;
        color: $button_off_text;
    }
    QLineEdit {
        border: 1px solid $field_border;
        border-radius: 6px;
        padding: 6px 10px;
        selection-background-color: $button;
        selection-color: white;
    }
    QLineEdit:focus {
        border-color: $accent;
    }
    QListWidget {
        background-color: $window;
        border: 1px solid $border;
        border-radius: 6px;
        padding: 4px;
    }
    QStatusBar {
        background-color: $hover;
        border-top: 1px solid $border;
        padding: 2px 8px;
        font-size: 11px;
        color: $muted;
    }
    QMenuBar {
        background-color: $window;
        border-bottom: 1px solid $border;
        padding: 2px;
    }
    QMenuBar::item {
        padding: 6px 16px;
        border-radius: 4px;
    }
    QMenuBar::item:selected {
        background-color: $border;
    }
    QMenu {
        background-color: $surface;
        border: 1px solid $border;
        border-radius: 6px;
        padding: 4px;
    }
    QMenu::item {
        padding: 6px 24px;
        border-radius: 4px;
    }
    QMenu::item:selected {
        background-color: $button;
        color: white;
    }
    QLabel {
        color: $label;
    }
    QToolButton {
        color: $muted;
        background-color: transparent;
        border: none;
        border-radius: 6px;
        padding: 4px 8px;
        font-size: 15px;
    }
    QToolButton:hover {
        background-color: $hover;
    }
    QToolButton:disabled {
        color: $disabled;
    }
    QToolButton::menu-indicator {
        image: none;
    }
    #attachButton {
        color: $accent;
        background-color: $surface;
        border: 1px solid $field_border;
        font-size: 18px;
        padding: 5px 0;
    }
    #attachButton:hover {
        background-color: $hover;
    }
    #sidebar {
        background-color: $surface;
        border-right: 1px solid $border;
    }
    #sidebarHeading {
        color: $muted;
        font-weight: 700;
    }
    #headerBar {
        background-color: $surface;
        border: 1px solid $border;
        border-radius: 10px;
    }
    #workdirLabel {
        color: $accent;
    }
    #statusPill {
        color: $idle;
        background-color: $idle_back;
        border-radius: 9px;
        padding: 2px 10px;
        font-weight: 600;
    }
    #statusPill[busy="true"] {
        color: $busy;
        background-color: $busy_back;
    }
    #sessionList {
        background-color: $surface;
        border: none;
        padding: 0;
    }
    #sessionList::item {
        color: $text;
        border-radius: 8px;
    }
    #sessionList::item:hover {
        background-color: $hover;
    }
    #sessionList::item:selected {
        background-color: $tint;
    }
    #newSession {
        color: $accent;
        background-color: $tint;
        border: 1px solid $accent;
        border-radius: 8px;
        padding: 6px 12px;
        text-align: left;
    }
    #newSession:hover {
        background-color: $tint_hover;
    }
    #commandButton {
        color: $muted;
        background-color: $window;
        border: 1px solid $border;
        border-radius: 8px;
        padding: 6px 8px;
        text-align: left;
    }
    #commandButton:hover {
        color: $text;
        background-color: $hover;
    }
    #dropHint {
        color: $hint;
        font-size: 11px;
        font-weight: 600;
        padding: 2px 4px;
    }
    QToolTip {
        color: $text;
        background-color: $surface;
        border: 1px solid $border;
    }
""")
