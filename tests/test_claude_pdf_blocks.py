"""Claude adapter: natively routed PDF attachments become document blocks."""

from __future__ import annotations

from uagent.providers.llm_claude import (
    _attachment_document_blocks,
    _request_pdf_allowance,
)

DATA_URL = "data:application/pdf;base64,JVBERi0xLjQK"


def test_a_routed_pdf_becomes_a_base64_document_block():
    message = {
        "role": "user",
        "content": "summarize",
        "attachments": [
            {
                "type": "file",
                "mime": "application/pdf",
                "data_url": DATA_URL,
                "pages": 1,
            }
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
            {
                "mime": "application/pdf",
                "data_url": DATA_URL,
                "pages": 1,
                "native": False,
            },
            # Page count unknown.
            {"mime": "application/pdf", "data_url": DATA_URL},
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


def _pdf(pages):
    return {"mime": "application/pdf", "data_url": DATA_URL, "pages": pages}


def test_the_page_budget_covers_the_whole_request_newest_first():
    older = _pdf(60)
    newer = _pdf(60)
    newest = _pdf(30)
    messages = [
        {"role": "user", "content": "a", "attachments": [older]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "b", "attachments": [newer, newest]},
    ]

    allowed = _request_pdf_allowance(messages)

    # 30 + 60 fit in 100 pages; the older 60 would not.
    assert allowed == {id(newer), id(newest)}
    assert _attachment_document_blocks(messages[0], allowed) == []
    assert len(_attachment_document_blocks(messages[2], allowed)) == 2


def test_the_size_budget_covers_the_whole_request(monkeypatch):
    from uagent.providers import llm_claude

    monkeypatch.setattr(llm_claude, "_REQUEST_PDF_BYTE_BUDGET", 10)
    big = {
        "mime": "application/pdf",
        "data_url": "data:application/pdf;base64," + "A" * 12,  # 9 bytes
        "pages": 1,
    }
    other = dict(big)
    messages = [{"role": "user", "content": "x", "attachments": [big, other]}]

    assert _request_pdf_allowance(messages) == {id(other)}
