"""Attachment routing against the real llmcapa catalog (llmcapa >= 0.6.18).

0.6.18 corrected the file-input data: the OpenAI models that accept
files and Gemini 2.5 Flash now report ``file`` input with a document
profile, so their PDFs go natively. These checks guard that the shipped
catalog and uag's routing keep agreeing (agent-requests #8 / #9).
"""

from __future__ import annotations

import importlib.metadata

import pytest

from uagent import attachment_routing as routing

llmcapa = pytest.importorskip("llmcapa")


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split(".")[:3] if part.isdigit())


try:
    _INSTALLED = importlib.metadata.version("llmcapa")
except importlib.metadata.PackageNotFoundError:  # a source checkout
    _INSTALLED = getattr(llmcapa, "__version__", "0")
pytestmark = pytest.mark.skipif(
    _version(_INSTALLED) < (0, 6, 18), reason="needs llmcapa >= 0.6.18"
)

PDF = "application/pdf"
MB = 1_000_000


def _route(provider, model, *, size=MB, pages=10, responses=None):
    return routing.route_attachment(
        media_type=PDF,
        size=size,
        provider=provider,
        model=model,
        use_responses_api=responses,
        page_count=pages,
    )


@pytest.mark.parametrize("model", ["gpt-5.2", "gpt-5.4"])
@pytest.mark.parametrize("responses", [True, False])
def test_openai_pdfs_go_natively(model, responses) -> None:
    assert _route("openai", model, responses=responses) == routing.NATIVE
    # Over the adapter's 32 MiB ceiling they stay path-only.
    assert _route("openai", model, size=60 * MB, responses=responses) == routing.PATH


@pytest.mark.parametrize("model", ["gemini-2.5-flash", "gemini-2.5-pro"])
def test_gemini_pdfs_go_natively(model) -> None:
    assert _route("gemini", model) == routing.NATIVE
    assert _route("gemini", model, size=30 * MB, pages=300) == routing.NATIVE


@pytest.mark.parametrize(
    "model", ["claude-opus-4-8", "claude-sonnet-4-6", "claude-haiku-4-5"]
)
def test_claude_pdfs_go_natively(model) -> None:
    assert _route("claude", model) == routing.NATIVE


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.mark.parametrize("model", ["gpt-5.2", "gpt-5.4"])
def test_openai_office_documents_go_natively_on_the_responses_api(model) -> None:
    def route(responses):
        return routing.route_attachment(
            media_type=DOCX,
            size=MB,
            provider="openai",
            model=model,
            use_responses_api=responses,
        )

    assert route(True) == routing.NATIVE
    assert route(False) == routing.PATH
