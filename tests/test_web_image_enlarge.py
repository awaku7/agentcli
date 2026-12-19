"""Regression checks for enlarging chat attachment images in the Web UI.

Attachment images arrive with a data: URL src. Browsers block
window.open() navigation to data: URLs, so the old click handler
silently did nothing and the image could not be enlarged. The image
now opens in an in-page overlay instead.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_message_image_click_opens_in_page_overlay() -> None:
    source = (ROOT / "frontend/src/lib/components/Message.svelte").read_text(
        encoding="utf-8"
    )

    assert "window.open(src" not in source
    assert "enlarged = { src, name: att.name || 'image' }" in source
    assert "max-w-[95vw]" in source
    assert "max-h-[95vh]" in source
    assert "enlarged = null" in source
    assert "e.key === 'Escape'" in source
    # The overlay offers a download of the same src the browser already
    # holds: the data URL is the file's raw bytes (no recompression in
    # image_file_to_data_url) and /local-file serves the file itself,
    # so the download is the original quality.
    assert "download={enlarged.name}" in source
    assert "href={enlarged.src}" in source


def test_shipped_bundle_contains_the_overlay() -> None:
    bundle = (ROOT / "src/uagent/static/assets/index.js").read_text(encoding="utf-8")

    assert "95vw" in bundle
    assert "95vh" in bundle
    assert "window.open" not in bundle
