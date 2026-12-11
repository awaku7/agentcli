"""Claude adapter: natively routed PDF attachments become document blocks."""

from __future__ import annotations

from uagent.providers.llm_claude import _attachment_document_blocks

DATA_URL = "data:application/pdf;base64,JVBERi0xLjQK"


def test_a_routed_pdf_becomes_a_base64_document_block():
    message = {
        "role": "user",
        "content": "summarize",
        "attachments": [
            {"type": "file", "mime": "application/pdf", "data_url": DATA_URL}
        ],
    }

    assert _attachment_document_blocks(message) == [
        {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": "JVBERi0xLjQK",
            },
        }
    ]


def test_other_attachments_are_not_documents():
    message = {
        "attachments": [
            # Routed to the path.
            {"mime": "application/pdf", "data_url": DATA_URL, "native": False},
            # No bytes (a file named by path only).
            {"mime": "application/pdf", "saved_path": "/tmp/r.pdf"},
            # Not a PDF.
            {"mime": "image/png", "data_url": "data:image/png;base64,iVBORw0K"},
            # Not base64.
            {"mime": "application/pdf", "data_url": "data:application/pdf,%25PDF"},
            "junk",
        ]
    }

    assert _attachment_document_blocks(message) == []


def test_a_message_without_attachments_has_no_documents():
    assert _attachment_document_blocks({"role": "user", "content": "hi"}) == []
