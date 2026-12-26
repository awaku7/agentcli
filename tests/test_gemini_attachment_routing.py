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


def test_a_small_video_file_becomes_an_inline_video_part(tmp_path):
    video_bytes = b"fake-video-bytes"
    video = tmp_path / "clip.mp4"
    video.write_bytes(video_bytes)

    part = _attachment_to_gemini_part(
        {"type": "file", "mime": "video/mp4", "saved_path": str(video)}
    )

    assert _inline(part) == ("video/mp4", video_bytes)


def test_an_oversized_video_stays_path_only(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10_000_001)

    assert (
        _attachment_to_gemini_part(
            {"type": "file", "mime": "video/mp4", "saved_path": str(video)}
        )
        is None
    )


def test_an_unmarked_image_is_still_sent():
    att = {"type": "image", "mime": "image/png", "data_url": DATA_URL}

    assert _attachment_to_gemini_part(att) is not None


# --- PDF (#680) ------------------------------------------------------------

PDF = b"%PDF-1.4\n"
PDF_URL = "data:application/pdf;base64," + base64.b64encode(PDF).decode()


def _pdf(pages=1, **extra):
    return dict(
        {"type": "file", "mime": "application/pdf", "data_url": PDF_URL},
        pages=pages,
        **extra,
    )


def _inline(part):
    inline = part.inline_data
    return inline.mime_type, inline.data


def test_a_routed_pdf_becomes_an_inline_pdf_part_within_the_budget():
    att = _pdf()

    part = _attachment_to_gemini_part(att, {id(att)})
    assert _inline(part) == ("application/pdf", PDF)
    # Without an allowance, or outside it, the PDF is not sent.
    assert _attachment_to_gemini_part(att) is None
    assert _attachment_to_gemini_part(att, set()) is None


def test_a_pdf_the_routing_did_not_send_is_never_sent():
    for att in (_pdf(native=False), _pdf(pages=None)):
        assert _attachment_to_gemini_part(att, {id(att)}) is None


def test_another_document_is_not_relabelled_as_an_image():
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    att = {"type": "file", "mime": docx, "data_url": f"data:{docx};base64,UEsDBA=="}

    assert _attachment_to_gemini_part(att) is None


def test_the_request_keeps_the_newest_pdfs_within_1000_pages():
    from uagent.providers.llm_gemini import _request_pdf_allowance

    old, new = _pdf(600), _pdf(600)
    messages = [
        {"role": "user", "content": "a", "attachments": [old]},
        {"role": "user", "content": "b", "attachments": [new]},
    ]
    assert _request_pdf_allowance(messages) == {id(new)}


def test_the_interactions_input_carries_a_video():
    from uagent.providers.llm_gemini_interactions import _build_interaction_input

    video = {
        "type": "file",
        "mime": "video/mp4",
        "data_url": "data:video/mp4;base64," + base64.b64encode(b"video").decode(),
    }
    messages = [{"role": "user", "content": "Describe this", "attachments": [video]}]

    steps, _system = _build_interaction_input(messages)

    assert steps[0]["content"][-1] == {
        "type": "video",
        "mime_type": "video/mp4",
        "data": base64.b64encode(b"video").decode(),
    }


def test_the_interactions_input_carries_a_document():
    from uagent.providers.llm_gemini_interactions import _build_interaction_input

    messages = [{"role": "user", "content": "Summarize", "attachments": [_pdf()]}]

    steps, _system = _build_interaction_input(messages)
    (step,) = steps
    document = [c for c in step["content"] if c["type"] == "document"]
    assert document == [
        {
            "type": "document",
            "mime_type": "application/pdf",
            "data": base64.b64encode(PDF).decode(),
        }
    ]


def test_vertex_ai_keeps_the_newest_pdfs_within_its_own_size():
    from uagent.providers.llm_gemini import _request_pdf_allowance
    from uagent.providers.llm_gemini_interactions import _build_interaction_input

    data = base64.b64encode(b"%PDF-1.4\n" + b"x" * (8 * 1024 * 1024)).decode()
    old, new = (_pdf(data_url=f"data:application/pdf;base64,{data}") for _ in "ab")
    messages = [
        {"role": "user", "content": "a", "attachments": [old]},
        {"role": "user", "content": "b", "attachments": [new]},
    ]
    assert _request_pdf_allowance(messages, "", "gemini") == {id(old), id(new)}
    assert _request_pdf_allowance(messages, "", "vertexai") == {id(new)}

    steps, _system = _build_interaction_input(messages, provider="vertexai")
    sent = [c["type"] for step in steps for c in step["content"]]
    assert sent.count("document") == 1
