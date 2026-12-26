"""How an attachment reaches the model: natively, or by path for tools.

One decision for every entry point (AG-UI, Web UI, GUI; issue #680).
An attachment is always saved and given to the model by path, so tools
can read it.  It is *also* sent in the provider's own input form
("native") only when both hold:

1. the adapter can send that kind and media type — the adapter support
   table below (images: the provider registry's chat-vision transport,
   via :func:`util_image.provider_allows_chat_vision`), and
2. the model supports that input — llmcapa (images: vision; documents:
   file input; audio / video: audio / video input).

If either is missing, or the settings say ``native=off``, or the file
is over a size limit, the attachment goes by path only.  For images an
*unknown* model keeps the native image part (what every entry point
did before); for the other kinds an unknown model goes by path, so a
guess never turns into a failed request.

The adapter support table lists only what an adapter already sends
natively (Gemini / Vertex AI audio, Claude, Gemini, Vertex AI and OpenAI PDFs); further pairs are added one at a
time as each adapter gains its native part shape (issue #680, route
A).  A message attachment routed to the path is marked
``"native": False`` so no adapter sends it natively anyway.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .runtime.attachment_settings import AttachmentSettings, attachment_settings

NATIVE = "native"
PATH = "path"

KIND_IMAGE = "image"
KIND_DOCUMENT = "document"
KIND_AUDIO = "audio"
KIND_VIDEO = "video"
KIND_TEXT = "text"
KIND_OTHER = "other"

# OpenAI's current Responses video_read tool is documented for this model.
# The model catalog can lag newly released capability metadata, so keep this
# explicit provider/tool allowlist separate from generic video_input flags.
OPENAI_VIDEO_READ_MODELS = frozenset({"gpt-6.3-astra"})

_DOCUMENT_TYPES = frozenset(
    {
        "application/pdf",
        "application/msword",
        "application/rtf",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
    }
)


@dataclass(frozen=True)
class NativeInput:
    """What one adapter can send natively for one kind of attachment.

    ``media_types`` holds exact types or ``type/*`` wildcards.
    """

    media_types: frozenset[str]
    max_bytes: int = 0  # 0 = no adapter-side limit
    # PDF page limit (0 = none).  Every PDF needs a known page count to
    # go natively (adapters budget pages per request and send only PDFs
    # with ``pages``); one whose pages cannot be counted goes by path.
    max_pages: int = 0
    # Exact types the adapter sends natively only on the Responses API.
    responses_media_types: frozenset[str] = frozenset()
    # Only for Gemini models whose output is text alone.
    text_gemini_only: bool = False

    def accepts(self, media_type: str) -> bool:
        if media_type in self.media_types:
            return True
        major = media_type.split("/", 1)[0]
        return f"{major}/*" in self.media_types


# provider -> kind -> NativeInput.  Images are not listed: their
# transport is the provider registry's chat-vision format.  Entries
# record what an adapter already sends natively today: the Gemini /
# Vertex AI adapter turns audio and small video attachments into inline
# parts (providers/llm_gemini.py).
_GEMINI_AUDIO = NativeInput(media_types=frozenset({"audio/*"}), max_bytes=10_000_000)
_GEMINI_VIDEO = NativeInput(media_types=frozenset({"video/*"}), max_bytes=10_000_000)
# Claude: PDF as a base64 ``document`` block (providers/llm_claude.py).
# The request limit is platform-dependent (128 MB on the first-party API)
# and applies to the whole request, so one file is capped well below it
# (24 MiB, about 32 MB as base64); the page limit is 600, or 100 below a
# 1M-token context.  ``max_pages`` is the default for every model: each
# page costs text and image tokens, so 100 keeps a PDF from filling the
# context.  UAGENT_ATTACHMENT_NATIVE_MAX_PAGES raises it up to the model's
# own limit (llmcapa ``document.max_pages``); see :func:`pdf_page_limit`.
_CLAUDE_PDF = NativeInput(
    media_types=frozenset({"application/pdf"}),
    max_bytes=24 * 1024 * 1024,
    max_pages=100,
)
# Gemini API (not Vertex AI, whose PDF limits differ by model): inline
# PDFs up to 50 MB and 1000 pages; inline data is 100 MB per request
# (docs: Document understanding, File input methods).  One file is capped
# at 32 MiB (the most any entry point reads to count pages) so its base64
# form stays well inside the request; the page limit applies to the whole
# request, so the adapter budgets it too.
_GEMINI_PDF = NativeInput(
    media_types=frozenset({"application/pdf"}),
    max_bytes=32 * 1024 * 1024,
    max_pages=1000,
)

# Vertex AI: the limits differ by model.  Those for text take 1000 or 3000
# pages per PDF and at least 50 MiB inline, but some image models take 3
# pages or what fits a small context (docs: Document understanding).  llmcapa
# has no page limits for this provider, so models that output more than text
# stay on the path (``text_gemini_only``).  Google's documents disagree about the size of a
# whole request (20 MB in Firebase's); 14 MiB stays below that as base64.
_VERTEX_PDF = NativeInput(
    media_types=frozenset({"application/pdf"}),
    max_bytes=14 * 1024 * 1024,
    max_pages=1000,
    text_gemini_only=True,
)

# OpenAI (Chat Completions ``file`` parts, Responses ``input_file``): each
# file under 50 MB and 50 MB across the request's files (docs: File
# inputs); no page limit is documented.  One file is capped at 32 MiB, like
# Gemini; the request-wide size is budgeted where the parts are built
# (runtime/provider_context.py).
# The Responses API also takes Office and other documents as
# ``input_file`` (docs: File inputs; llmcapa lists them in
# ``document.input_mime_types``); Chat Completions ``file`` parts take PDFs
# only.  Plain text types are inlined into the message instead.
_OPENAI_RESPONSES_DOCUMENTS = frozenset(
    {
        "application/msword",
        "application/rtf",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
    }
)
_OPENAI_PDF = NativeInput(
    media_types=frozenset({"application/pdf"}),
    max_bytes=32 * 1024 * 1024,
    responses_media_types=_OPENAI_RESPONSES_DOCUMENTS,
)
_OPENAI_VIDEO = NativeInput(
    media_types=frozenset(),
    max_bytes=50_000_000,
    responses_media_types=frozenset({"video/mp4"}),
)

ADAPTER_NATIVE_INPUTS: dict[str, dict[str, NativeInput]] = {
    "gemini": {
        "audio": _GEMINI_AUDIO,
        "document": _GEMINI_PDF,
        "video": _GEMINI_VIDEO,
    },
    "vertexai": {
        "audio": _GEMINI_AUDIO,
        "document": _VERTEX_PDF,
        "video": _GEMINI_VIDEO,
    },
    "claude": {"document": _CLAUDE_PDF},
    "openai": {"document": _OPENAI_PDF, "video": _OPENAI_VIDEO},
}


def pdf_page_count(data: bytes) -> int | None:
    """Pages of a PDF, or None when it cannot be read (pypdf missing,
    damaged or encrypted file).  Callers pass this to
    :func:`route_attachment` for PDFs."""
    try:
        import io

        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return None
        return len(reader.pages)
    except Exception:
        return None


def needs_page_count(media_type: str) -> bool:
    return (media_type or "").strip().lower() == "application/pdf"


def responses_transport(provider: str, model: Any = None) -> bool:
    """Whether the next round for ``provider`` will use the Responses API
    (``capability_resolver.responses_transport_selected``); False when it
    cannot be told."""
    try:
        from . import llmcapa_util
        from .runtime.capability_resolver import responses_transport_selected

        mid = (model or "").strip() or llmcapa_util.current_model(provider)
        return bool(responses_transport_selected(provider, mid))
    except Exception:
        return False


def document_attachment_data(att: Any) -> tuple[str, int | None, str] | None:
    """(base64 data, pages, media type) of a natively routed document.

    A PDF qualifies as :func:`pdf_attachment_data` says (pages known); any
    other document type in ``_DOCUMENT_TYPES`` qualifies with a base64
    ``data_url`` and pages None.  OpenAI's file parts take these.
    """
    pdf = pdf_attachment_data(att)
    if pdf is not None:
        return pdf[0], pdf[1], "application/pdf"
    if not isinstance(att, dict) or att.get("native") is False:
        return None
    media_type = str(att.get("mime") or "").strip().lower()
    if media_type == "application/pdf" or media_type not in _DOCUMENT_TYPES:
        return None
    data_url = att.get("data_url")
    if not isinstance(data_url, str) or not data_url.startswith("data:"):
        return None
    header, _, data = data_url.partition(",")
    if ";base64" not in header or not data:
        return None
    return data, None, media_type


def turn_native_attachment(att: Any) -> dict[str, Any] | None:
    """The entry to keep on this turn's history message, or None.

    For a host that strips attachments from its history (the Web UI): a
    natively routed document is kept as it is, and a natively routed video
    without its data URL, since its adapter reads ``saved_path``.
    """
    if document_attachment_data(att) is not None:
        return att
    if not isinstance(att, dict) or att.get("native") is False:
        return None
    if media_kind(str(att.get("mime") or "")) != KIND_VIDEO:
        return None
    if not att.get("saved_path"):
        return None
    return {key: value for key, value in att.items() if key != "data_url"}


def pdf_attachment_data(att: Any) -> tuple[str, int] | None:
    """(base64 data, pages) of a natively routed PDF attachment, or None.

    It qualifies when it is a PDF (``mime``) with a base64 ``data_url``,
    a known page count (``pages``) and is not marked ``"native": False``.
    Adapters send only these.
    """
    if not isinstance(att, dict) or att.get("native") is False:
        return None
    if str(att.get("mime") or "").strip().lower() != "application/pdf":
        return None
    data_url = att.get("data_url")
    if not isinstance(data_url, str) or not data_url.startswith("data:"):
        return None
    header, _, data = data_url.partition(",")
    if ";base64" not in header or not data:
        return None
    pages = att.get("pages")
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 1:
        return None
    return data, pages


def request_pdf_allowance(
    messages: list[dict[str, Any]],
    *,
    page_budget: int,
    byte_budget: int,
    documents: bool = False,
) -> set[int]:
    """ids of the PDF attachments that fit one request's budgets.

    Providers limit PDF pages (and size) per request, and a conversation
    keeps earlier PDFs.  Newest first: the latest PDFs are kept, older
    ones that would push the request over a budget stay path-only (the
    text still names their path).  With ``documents``, other natively
    routed documents (:func:`document_attachment_data`) count too: they
    share the size budget and use no pages.
    """
    allowed: set[int] = set()
    pages_left = page_budget
    bytes_left = byte_budget
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        for att in reversed(message.get("attachments") or []):
            if documents:
                found_doc = document_attachment_data(att)
                if found_doc is None:
                    continue
                data, pages, _media_type = found_doc
            else:
                found = pdf_attachment_data(att)
                if found is None:
                    continue
                data, pages = found
            size = len(data) * 3 // 4
            if (pages or 0) > pages_left or size > bytes_left:
                continue
            pages_left -= pages or 0
            bytes_left -= size
            allowed.add(id(att))
    return allowed


def _model_max_pages(model: Any, provider: str) -> int | None:
    """llmcapa's PDF page limit for the model (``document.max_pages``)."""
    try:
        from . import llmcapa_util

        mid = (model or "").strip() or llmcapa_util.current_model(provider)
        cap = llmcapa_util.get_capability(mid, provider) if mid else None
        limit = getattr(getattr(cap, "document", None), "max_pages", None)
    except Exception:
        return None
    return limit if isinstance(limit, int) and limit > 0 else None


def pdf_page_limit(
    provider: str,
    model: Any = None,
    *,
    settings: AttachmentSettings | None = None,
    table: Mapping[str, Mapping[str, NativeInput]] | None = None,
) -> int:
    """PDF pages one request may carry natively to ``provider`` (0 = no limit).

    Without ``UAGENT_ATTACHMENT_NATIVE_MAX_PAGES`` it is the adapter's
    default (``NativeInput.max_pages``: Claude 100, Gemini 1000, OpenAI
    none).  With it, the setting applies, but never above the model's own
    limit: llmcapa's ``document.max_pages`` when known (Claude: 600 with
    a 1M-token context, else 100), else the adapter's default.  One file
    and the request-wide budget use the same value.
    """
    settings = settings or attachment_settings()
    prov = (provider or "").strip().lower()
    adapters = ADAPTER_NATIVE_INPUTS if table is None else table
    entry = (adapters.get(prov) or {}).get(KIND_DOCUMENT)
    adapter_default = entry.max_pages if entry is not None else 0
    wanted = settings.native_max_pages
    if not wanted:
        return adapter_default
    ceiling = _model_max_pages(model, prov) or adapter_default
    return min(wanted, ceiling) if ceiling else wanted


# Page budget used when a provider has no page limit at all.
_UNLIMITED_PAGES = 1_000_000


def request_pdf_budget(provider: str, model: Any = None) -> tuple[int, int] | None:
    """(page budget, byte budget) the provider's adapter applies to the
    natively routed PDFs of one request, or None when it sends none.

    The byte budgets stay with each adapter; this looks them up, and the
    page budget is :func:`pdf_page_limit`, so a report of what was
    delivered (see ``agui_attachments.delivery_report``) applies the same
    request-wide limit the adapter does.
    """
    prov = (provider or "").strip().lower()
    try:
        if prov == "claude":
            from .providers import llm_claude as adapter

            byte_budget = adapter._REQUEST_PDF_BYTE_BUDGET
        elif prov == "gemini":
            from .providers import llm_gemini as adapter

            byte_budget = adapter._REQUEST_PDF_BYTE_BUDGET
        elif prov == "vertexai":
            # One file may use the whole of it.
            byte_budget = _VERTEX_PDF.max_bytes
        elif prov == "openai":
            from .runtime import provider_context as adapter

            byte_budget = adapter._FILE_PART_BYTE_BUDGET
        else:
            return None
        pages = pdf_page_limit(prov, model) or _UNLIMITED_PAGES
    except Exception:
        return None
    return pages, byte_budget


def request_pdf_allowance_for(
    messages: list[dict[str, Any]],
    provider: str,
    model: Any = None,
    *,
    documents: bool = False,
) -> set[int]:
    """:func:`request_pdf_allowance` with the provider's own budgets."""
    budget = request_pdf_budget(provider, model)
    if budget is None:
        return set()
    return request_pdf_allowance(
        messages, page_budget=budget[0], byte_budget=budget[1], documents=documents
    )


def media_kind(media_type: str) -> str:
    mt = (media_type or "").strip().lower()
    if mt.startswith("image/"):
        return KIND_IMAGE
    if mt.startswith("audio/"):
        return KIND_AUDIO
    if mt.startswith("video/"):
        return KIND_VIDEO
    if mt in _DOCUMENT_TYPES:
        return KIND_DOCUMENT
    if mt.startswith("text/"):
        return KIND_TEXT
    return KIND_OTHER


def _model_supports(kind: str, media_type: str, size: int, model: Any, provider: str):
    """llmcapa's answer for a non-image kind: True, False or None."""
    try:
        from . import llmcapa_util

        mid = (model or "").strip() or llmcapa_util.current_model(provider)
        cap = llmcapa_util.get_capability(mid, provider) if mid else None
    except Exception:
        return None
    if cap is None:
        return None
    try:
        if kind == KIND_DOCUMENT:
            if not cap.supports("file_input"):
                return False
            document = getattr(cap, "document", None)
            mime_types = tuple(getattr(document, "input_mime_types", ()) or ())
            if mime_types and media_type not in mime_types:
                return False
            limit = getattr(document, "max_input_bytes", None)
            if isinstance(limit, int) and limit > 0 and size > limit:
                return False
            return True
        if kind == KIND_AUDIO:
            return bool(cap.supports("audio_input"))
        if kind == KIND_VIDEO:
            return bool(cap.supports("video_input"))
    except Exception:
        return None
    return None


def _is_text_gemini(model: Any, provider: str) -> bool:
    """Whether the model is a Gemini one that llmcapa knows to output text only."""
    try:
        from . import llmcapa_util

        mid = (model or "").strip() or llmcapa_util.current_model(provider)
        cap = llmcapa_util.get_capability(mid, provider) if mid else None
        outputs = tuple(getattr(cap, "output_modalities", ()) or ())
    except Exception:
        return False
    return "gemini" in mid.lower() and outputs == ("text",)


def route_attachment(
    *,
    media_type: str,
    size: int,
    provider: str,
    model: str | None = None,
    use_responses_api: bool | None = None,
    settings: AttachmentSettings | None = None,
    table: Mapping[str, Mapping[str, NativeInput]] | None = None,
    page_count: int | None = None,
) -> str:
    """``NATIVE`` or ``PATH`` for one attachment (see the module docstring)."""
    settings = settings or attachment_settings()
    if settings.native == "off":
        return PATH
    if settings.native_max_bytes and size > settings.native_max_bytes:
        return PATH
    kind = media_kind(media_type)
    prov = (provider or "").strip().lower()
    if kind == KIND_IMAGE:
        if not prov:
            return PATH
        try:
            from .util_image import provider_allows_chat_vision

            allowed = provider_allows_chat_vision(
                prov, use_responses_api=use_responses_api, model_id=model
            )
        except Exception:
            return PATH
        return NATIVE if allowed else PATH
    if kind not in (KIND_DOCUMENT, KIND_AUDIO, KIND_VIDEO):
        return PATH
    adapters = ADAPTER_NATIVE_INPUTS if table is None else table
    entry = (adapters.get(prov) or {}).get(kind)
    mt = (media_type or "").strip().lower()
    if entry is None:
        return PATH
    if not entry.accepts(mt):
        if mt not in entry.responses_media_types:
            return PATH
        # Only the Responses API takes it; when the caller does not know
        # the transport, predict the next round's.
        responses = (
            responses_transport(prov, model)
            if use_responses_api is None
            else bool(use_responses_api)
        )
        if not responses:
            return PATH
    if entry.max_bytes and size > entry.max_bytes:
        return PATH
    if needs_page_count(mt) and page_count is None:
        return PATH
    if needs_page_count(mt) and page_count is not None:
        limit = pdf_page_limit(prov, model, settings=settings, table=adapters)
        if limit and page_count > limit:
            return PATH
    model_support = _model_supports(kind, mt, size, model, prov)
    if entry.text_gemini_only and not _is_text_gemini(model, prov):
        return PATH
    if model_support is not True:
        normalized_model = str(model or "").strip().lower()
        if not (
            kind == KIND_VIDEO
            and prov == "openai"
            and normalized_model in OPENAI_VIDEO_READ_MODELS
        ):
            return PATH
    return NATIVE


def native_file_attachments(
    paths: list[str],
    *,
    provider: str,
    model: str | None = None,
    use_responses_api: bool | None = None,
    settings: AttachmentSettings | None = None,
) -> list[dict[str, Any]]:
    """Message ``attachments`` entries for local files routed natively.

    For entry points that name files by path (the GUI): each file the
    routing sends natively gets ``{type, mime, name, saved_path}`` and, for
    a document, its ``data_url``. Files routed to the path get nothing here;
    the caller already names them in the text.
    """
    import base64
    import mimetypes
    import os

    settings = settings or attachment_settings()
    entries: list[dict[str, Any]] = []
    for path in paths or []:
        if not isinstance(path, str) or not os.path.isfile(path):
            continue
        media_type = (mimetypes.guess_type(path)[0] or "").lower()
        kind = media_kind(media_type)
        if kind not in (KIND_DOCUMENT, KIND_AUDIO, KIND_VIDEO):
            continue
        size = os.path.getsize(path)
        data: bytes | None = None
        pages: int | None = None
        if kind == KIND_DOCUMENT and size <= 32 * 1024 * 1024:
            # A document's bytes become its data URL if it goes natively;
            # a PDF's pages are counted (adapters cap them).
            try:
                with open(path, "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            if needs_page_count(media_type):
                pages = pdf_page_count(data)
        if (
            route_attachment(
                media_type=media_type,
                size=size,
                provider=provider,
                model=model,
                use_responses_api=use_responses_api,
                settings=settings,
                page_count=pages,
            )
            != NATIVE
        ):
            continue
        entry: dict[str, Any] = {
            "type": "file",
            "mime": media_type,
            "name": os.path.basename(path),
            "saved_path": path,
        }
        if pages is not None:
            # Adapters budget pages across the request.
            entry["pages"] = pages
        if data is not None:
            entry["data_url"] = f"data:{media_type};base64," + base64.b64encode(
                data
            ).decode("ascii")
        entries.append(entry)
    return entries
