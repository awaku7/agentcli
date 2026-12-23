"""Typeface choice for the GUI. Free of Qt for testing."""

from __future__ import annotations

import sys

EMOJI_FONT = "Noto Color Emoji"

# Han characters are drawn differently per language, so the matching variant
# comes first; the region suffixes are those of the Google and CJK releases.
_HAN_VARIANTS = {"ko": "KR", "zh_CN": "SC", "zh_TW": "TC"}


def text_font_families(lang: str, platform: str = sys.platform) -> list[str]:
    """Return Noto Sans families, then the platform's own sans-serif type."""
    region = _HAN_VARIANTS.get(lang.replace("-", "_"), "JP")
    if platform == "win32":
        fallback = ["Segoe UI Variable", "Segoe UI", "Yu Gothic UI"]
    elif platform == "darwin":
        fallback = ["SF Pro", "Helvetica Neue", "Hiragino Sans"]
    else:
        fallback = ["sans-serif"]
    return [
        "Noto Sans",
        f"Noto Sans {region}",
        f"Noto Sans CJK {region}",
        *fallback,
    ]
