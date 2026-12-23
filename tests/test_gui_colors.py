from __future__ import annotations

import json
import re

import pytest

from uagent.scheckgui_impl import config, state
from uagent.scheckgui_impl.colors import DARK, LIGHT


def _luminance(color: str) -> float:
    parts = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("colors", [LIGHT, DARK], ids=["light", "dark"])
def test_text_is_readable(colors) -> None:
    for text, back in (
        (colors.text, colors.surface),
        (colors.label, colors.window),
        (colors.muted, colors.hover),
        (colors.hint, colors.window),
        (colors.accent, colors.surface),
        (colors.accent, colors.tint),
        ("#ffffff", colors.button),
        ("#ffffff", colors.button_hover),
        (colors.idle, colors.idle_back),
        (colors.busy, colors.busy_back),
    ):
        assert _contrast(text, back) >= 4.4, (text, back)


def test_dark_log_colours_are_readable_and_reversible() -> None:
    for light in ("#dc2626", "#16a34a", "#ca8a04", "#2f6f73", "#0891b2", "#6b7280"):
        dark = DARK.log(light)
        assert _contrast(dark, DARK.surface) >= 4.5
        assert LIGHT.log(light) == light
        assert DARK.recolored(light) == dark
        assert LIGHT.recolored(dark) == light
    assert DARK.log("#123456") == "#123456"


def test_stylesheets_differ_only_in_colours() -> None:
    def outline(sheet: str) -> str:
        return re.sub(r"#[0-9a-f]{6}", "color", sheet)

    assert "$" not in DARK.stylesheet()
    assert outline(LIGHT.stylesheet()) == outline(DARK.stylesheet())


def test_theme_and_font_size_share_one_file(tmp_path, monkeypatch) -> None:
    path = tmp_path / "gui.json"
    monkeypatch.setattr(state, "_FONT_SIZE_CONFIG_FILE", str(path))
    assert config._load_theme_config() == "system"
    config._save_theme_config("dark")
    config._save_font_size_config(2)
    assert config._load_theme_config() == "dark"
    assert config._load_font_size_config() == 2

    for broken in ({"theme": ["x"], "font_size": "big"}, [], {"font_size": 9}):
        path.write_text(json.dumps(broken), encoding="utf-8")
        assert config._load_theme_config() == "system"
        assert config._load_font_size_config() == 1
