"""The Gemini adapter honors the shared routing's path-only mark."""

from __future__ import annotations

import base64

import pytest

pytest.importorskip("google.genai")

from uagent.providers.llm_gemini import _attachment_to_gemini_part  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nfake"
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


def test_an_attachment_marked_not_native_is_never_sent():
    att = {"type": "file", "mime": "image/png", "data_url": DATA_URL, "native": False}

    assert _attachment_to_gemini_part(att) is None


def test_a_saved_file_marked_not_native_is_not_read(tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF....")

    att = {"type": "file", "mime": "audio/wav", "saved_path": str(audio)}

    assert _attachment_to_gemini_part(dict(att, native=False)) is None
    assert _attachment_to_gemini_part(att) is not None


def test_an_unmarked_image_is_still_sent():
    att = {"type": "image", "mime": "image/png", "data_url": DATA_URL}

    assert _attachment_to_gemini_part(att) is not None
