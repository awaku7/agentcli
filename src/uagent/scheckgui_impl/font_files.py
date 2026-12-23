"""Noto fonts that the GUI downloads when they are missing. Free of Qt.

The files come from Google Fonts at a fixed commit and are used only when size and
SHA-256 match. They are licensed under the SIL Open Font License.
"""

from __future__ import annotations

import hashlib
import os
import ssl
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

from ..utils.paths import get_state_dir
from .fonts import EMOJI_FONT, han_region

_BASE_URL = (
    "https://raw.githubusercontent.com/google/fonts/"
    "ba5b6e57f9ba58c967fbe54dafb5eaa12fcc77c9/ofl/"
)


@dataclass(frozen=True)
class FontFile:
    family: str
    source: str
    size: int
    sha256: str

    @property
    def path(self) -> Path:
        # The hash keeps files of different releases apart.
        name = f"{self.family.replace(' ', '')}-{self.sha256[:12]}.ttf"
        return get_state_dir() / "fonts" / name

    def is_cached(self) -> bool:
        try:
            return self.path.stat().st_size == self.size
        except OSError:
            return False


_LATIN = FontFile(
    "Noto Sans",
    "notosans/NotoSans[wdth,wght].ttf",
    2049096,
    "bfb7bb691513f12e734dc346c03a03f784912432d7e3fa8e56efcf906fe86b3d",
)
_HAN = {
    "JP": FontFile(
        "Noto Sans JP",
        "notosansjp/NotoSansJP[wght].ttf",
        9589900,
        "c2f3b4d463500a2ddcd3849cded1fceeb9fd6d1c32e6cbecd568453ba50fc68f",
    ),
    "KR": FontFile(
        "Noto Sans KR",
        "notosanskr/NotoSansKR[wght].ttf",
        10414588,
        "194018e6b2b293a7964f037b25c0249ce1418bc9ab3c971060a03aa57861e252",
    ),
    "SC": FontFile(
        "Noto Sans SC",
        "notosanssc/NotoSansSC[wght].ttf",
        17772300,
        "a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da",
    ),
    "TC": FontFile(
        "Noto Sans TC",
        "notosanstc/NotoSansTC[wght].ttf",
        11941968,
        "864727d210d54f2537bbe23b3a839436c3992af72de9322af5270897246bd44f",
    ),
}
_EMOJI = FontFile(
    EMOJI_FONT,
    "notocoloremoji/NotoColorEmoji-Regular.ttf",
    25332736,
    "4d82a18d8d95f60ba883ce242bbadbf84a576e987745dd7ba38d71c67cff2d73",
)


def missing_fonts(lang: str, installed: Collection[str]) -> list[FontFile]:
    """Return the fonts for ``lang`` that the system does not have."""
    region = han_region(lang)
    text = _HAN[region] if region else _LATIN
    names = {text.family, f"Noto Sans CJK {region}"} if region else {text.family}
    fonts = [] if names & set(installed) else [text]
    if EMOJI_FONT not in installed:
        fonts.append(_EMOJI)
    return fonts


def download_font(font: FontFile) -> Path:
    """Fetch one font into the state directory, or raise."""
    context = ssl.create_default_context()
    try:
        import certifi

        context.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    target = font.path
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{target.name}.{uuid.uuid4().hex}.part")
    digest = hashlib.sha256()
    received = 0
    try:
        with (
            urlopen(
                _BASE_URL + quote(font.source), timeout=30, context=context
            ) as response,
            open(partial, "wb") as output,
        ):
            while chunk := response.read(1 << 18):
                received += len(chunk)
                if received > font.size:
                    break
                digest.update(chunk)
                output.write(chunk)
        if received != font.size or digest.hexdigest() != font.sha256:
            raise ValueError(f"{font.family}: the downloaded file is not as expected")
        try:
            os.replace(partial, target)
        except OSError:
            # Another window may have finished first and be using the file.
            if not font.is_cached():
                raise
    finally:
        partial.unlink(missing_ok=True)
    return target
