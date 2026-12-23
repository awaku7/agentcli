"""Noto fonts that the GUI downloads when they are missing. Free of Qt.

The files come from the Google Fonts and Noto CJK repositories at fixed commits and
are used only when size and SHA-256 match. They are licensed under the SIL Open Font
License. The Han fonts are the static ones: Qt on Linux draws the variable release at
its thinnest weight.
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

_BASE_URL = "https://raw.githubusercontent.com/"
_GOOGLE_FONTS = "google/fonts/ba5b6e57f9ba58c967fbe54dafb5eaa12fcc77c9/ofl/"
_NOTO_CJK = (
    "notofonts/noto-cjk/f8d157532fbfaeda587e826d4cd5b21a49186f7c/Sans/SubsetOTF/"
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
        name = f"{self.family.replace(' ', '')}-{self.sha256[:12]}"
        return get_state_dir() / "fonts" / (name + Path(self.source).suffix)

    def is_cached(self) -> bool:
        try:
            return self.path.stat().st_size == self.size
        except OSError:
            return False


_LATIN = FontFile(
    "Noto Sans",
    _GOOGLE_FONTS + "notosans/NotoSans[wdth,wght].ttf",
    2049096,
    "bfb7bb691513f12e734dc346c03a03f784912432d7e3fa8e56efcf906fe86b3d",
)
_HAN = {
    "JP": (
        FontFile(
            "Noto Sans JP",
            _NOTO_CJK + "JP/NotoSansJP-Regular.otf",
            4533028,
            "dff723ba59d57d136764a04b9b2d03205544f7cd785a711442d6d2d085ac5073",
        ),
        FontFile(
            "Noto Sans JP",
            _NOTO_CJK + "JP/NotoSansJP-Bold.otf",
            4656448,
            "1b0edfb500b73a4fa8a4fcaae1bbbd403994e08e73e3e0da37e70d3853f42c5f",
        ),
    ),
    "KR": (
        FontFile(
            "Noto Sans KR",
            _NOTO_CJK + "KR/NotoSansKR-Regular.otf",
            4644748,
            "69975a0ac8472717870aefeab0a4d52739308d90856b9955313b2ad5e0148d68",
        ),
        FontFile(
            "Noto Sans KR",
            _NOTO_CJK + "KR/NotoSansKR-Bold.otf",
            4816044,
            "5a6ceb287ed2fc6cfc6213144ebea68cbd94b20fc9eb873d8486493bf02d9bda",
        ),
    ),
    "SC": (
        FontFile(
            "Noto Sans SC",
            _NOTO_CJK + "SC/NotoSansSC-Regular.otf",
            8331336,
            "faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9",
        ),
        FontFile(
            "Noto Sans SC",
            _NOTO_CJK + "SC/NotoSansSC-Bold.otf",
            8543168,
            "c6cb5a93abaa9edc8ee7463b7ebb7f42d618d40e6ed2f7a5371c97b0b64767c0",
        ),
    ),
    "TC": (
        FontFile(
            "Noto Sans TC",
            _NOTO_CJK + "TC/NotoSansTC-Regular.otf",
            5683368,
            "5bab0cb3c1cf89dde07c4a95a4054b195afbcfe784d69d75c340780712237537",
        ),
        FontFile(
            "Noto Sans TC",
            _NOTO_CJK + "TC/NotoSansTC-Bold.otf",
            5839972,
            "55420b259eb119bf5f2a0aadba10cf9d736c12d64ab93e78546d69ef5f43558b",
        ),
    ),
}
_EMOJI = FontFile(
    EMOJI_FONT,
    _GOOGLE_FONTS + "notocoloremoji/NotoColorEmoji-Regular.ttf",
    25332736,
    "4d82a18d8d95f60ba883ce242bbadbf84a576e987745dd7ba38d71c67cff2d73",
)


def missing_fonts(lang: str, installed: Collection[str]) -> list[FontFile]:
    """Return the fonts for ``lang`` that the system does not have."""
    region = han_region(lang)
    fonts: list[FontFile] = []
    if region:
        if not {f"Noto Sans {region}", f"Noto Sans CJK {region}"} & set(installed):
            fonts.extend(_HAN[region])
    elif _LATIN.family not in installed:
        fonts.append(_LATIN)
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
