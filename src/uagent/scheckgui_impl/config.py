"""GUI configuration helpers (split from scheckgui.py)."""

from __future__ import annotations

import json
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Optional

from . import state
from .colors import MODES


def _read_config() -> dict[str, Any]:
    if state._FONT_SIZE_CONFIG_FILE:
        try:
            data = json.loads(
                Path(state._FONT_SIZE_CONFIG_FILE).read_text(encoding="utf-8")
            )
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _update_config(**values: Any) -> None:
    if state._FONT_SIZE_CONFIG_FILE:
        try:
            p = Path(state._FONT_SIZE_CONFIG_FILE)
            p.parent.mkdir(parents=True, exist_ok=True)
            data = {**_read_config(), **values}
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def _load_font_size_config() -> int:
    """Load font size level from config file. Returns 0/1/2."""
    try:
        level = int(_read_config().get("font_size", 1))
    except (TypeError, ValueError):
        return 1
    return level if level in (0, 1, 2) else 1


def _save_font_size_config(level: int) -> None:
    _update_config(font_size=level)


def _load_theme_config() -> str:
    mode = _read_config().get("theme")
    return mode if mode in MODES else MODES[0]


def _save_theme_config(mode: str) -> None:
    _update_config(theme=mode)


@dataclass
class GuiConfig:
    provider: str
    model: str
    initial_file: Optional[str]


@dataclass
class HistoryEntry:
    text: str
    images: list[str]
    files: list[str]
