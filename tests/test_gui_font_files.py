from __future__ import annotations

import hashlib
import io

import pytest

from uagent.scheckgui_impl import font_files
from uagent.scheckgui_impl.font_files import FontFile, download_font, missing_fonts

DATA = b"font data" * 1000


@pytest.fixture
def font(monkeypatch, tmp_path):
    monkeypatch.setenv("UAGENT_STATE_DIR", str(tmp_path))
    return FontFile(
        "Noto Sans", "a/B[wght].ttf", len(DATA), hashlib.sha256(DATA).hexdigest()
    )


def _serve(monkeypatch, data: bytes) -> list[str]:
    urls: list[str] = []

    def fake_urlopen(url, **_kwargs):
        urls.append(url)
        return io.BytesIO(data)

    monkeypatch.setattr(font_files, "urlopen", fake_urlopen)
    return urls


@pytest.mark.parametrize(
    ("lang", "installed", "expected"),
    [
        ("ja", set(), ["Noto Sans JP", "Noto Color Emoji"]),
        ("ja", {"Noto Sans"}, ["Noto Sans JP", "Noto Color Emoji"]),
        ("ja", {"Noto Sans CJK JP", "Noto Color Emoji"}, []),
        ("zh-TW", {"Noto Sans CJK JP"}, ["Noto Sans TC", "Noto Color Emoji"]),
        ("en", set(), ["Noto Sans", "Noto Color Emoji"]),
        ("en", {"Noto Sans", "Noto Color Emoji"}, []),
    ],
)
def test_only_missing_fonts_for_the_language(lang, installed, expected) -> None:
    families = [font.family for font in missing_fonts(lang, installed)]
    assert list(dict.fromkeys(families)) == expected


def test_han_fonts_come_in_two_weights() -> None:
    sources = [font.source for font in missing_fonts("ja", {"Noto Color Emoji"})]
    assert [source.rsplit("-", 1)[1] for source in sources] == [
        "Regular.otf",
        "Bold.otf",
    ]


def test_download_is_checked_and_cached(font, monkeypatch) -> None:
    urls = _serve(monkeypatch, DATA)
    assert not font.is_cached()
    path = download_font(font)
    assert font.is_cached()
    assert path.read_bytes() == DATA
    assert urls[0].startswith("https://") and urls[0].endswith("/a/B%5Bwght%5D.ttf")


@pytest.mark.parametrize("data", [DATA[:-1], DATA + b"x", b"y" * len(DATA)])
def test_unexpected_data_is_rejected_and_removed(font, monkeypatch, data) -> None:
    _serve(monkeypatch, data)
    with pytest.raises(ValueError):
        download_font(font)
    assert not font.is_cached()
    assert list(font.path.parent.iterdir()) == []
