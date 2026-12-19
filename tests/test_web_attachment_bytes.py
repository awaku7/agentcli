"""Web attachments: the client receives bytes, never a server path.

``_enrich_message_attachments`` used to add a ``data_url`` only for
images; audio and other files reached the browser as a server-local
path (rendered through /local-file?path=...).  Every attachment kind
now goes out as a data URL built from the entry's inline base64 or
the local file's bytes, and the path keys are dropped from the
client-bound copy.
"""

from __future__ import annotations

import base64

from uagent.web_impl.helpers import _enrich_message_attachments

_PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-image-bytes"
_MP3_BYTES = b"ID3\x03\x00fake-audio-bytes"
_PDF_BYTES = b"%PDF-1.4 fake-pdf-bytes"


def _enrich(attachments: list) -> list:
    msg = {"role": "tool", "content": "done", "attachments": attachments}
    return _enrich_message_attachments(msg)["attachments"]


def test_image_file_goes_out_as_bytes_without_path(tmp_path) -> None:
    image = tmp_path / "gen_001.png"
    image.write_bytes(_PNG_BYTES)
    (entry,) = _enrich(
        [
            {
                "type": "image",
                "mime": "image/png",
                "name": "gen_001.png",
                "path": str(image),
            }
        ]
    )
    assert entry["data_url"] == "data:image/png;base64," + base64.b64encode(
        _PNG_BYTES
    ).decode("ascii")
    assert "path" not in entry


def test_audio_file_goes_out_as_bytes(tmp_path) -> None:
    audio = tmp_path / "voice.mp3"
    audio.write_bytes(_MP3_BYTES)
    (entry,) = _enrich(
        [{"type": "audio", "name": "voice.mp3", "saved_path": str(audio)}]
    )
    assert entry["data_url"] == "data:audio/mpeg;base64," + base64.b64encode(
        _MP3_BYTES
    ).decode("ascii")
    assert "saved_path" not in entry


def test_generic_file_goes_out_as_bytes(tmp_path) -> None:
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(_PDF_BYTES)
    (entry,) = _enrich([{"type": "file", "path": str(pdf)}])
    assert entry["data_url"] == "data:application/pdf;base64," + base64.b64encode(
        _PDF_BYTES
    ).decode("ascii")
    assert entry["name"] == "report.pdf"
    assert "path" not in entry


def test_inline_base64_uses_the_entry_mime() -> None:
    data = base64.b64encode(_PDF_BYTES).decode("ascii")
    (entry,) = _enrich(
        [
            {
                "type": "file",
                "mime": "application/pdf",
                "name": "inline.pdf",
                "data_base64": data,
            }
        ]
    )
    assert entry["data_url"] == f"data:application/pdf;base64,{data}"


def test_missing_file_keeps_no_path(tmp_path) -> None:
    (entry,) = _enrich(
        [
            {
                "type": "image",
                "mime": "image/png",
                "path": str(tmp_path / "gone.png"),
            }
        ]
    )
    assert "data_url" not in entry
    assert "path" not in entry
    assert entry["name"] == "gone.png"


def test_oversize_file_keeps_no_path(tmp_path) -> None:
    big = tmp_path / "big.bin"
    with open(big, "wb") as handle:
        handle.truncate(10_000_001)
    (entry,) = _enrich([{"type": "file", "name": "big.bin", "path": str(big)}])
    assert "data_url" not in entry
    assert "path" not in entry
