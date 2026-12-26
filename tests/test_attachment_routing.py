"""Shared attachment routing (attachment_routing.py, issue #680)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from uagent import attachment_routing as routing
from uagent.runtime.attachment_settings import AttachmentSettings

AUTO = AttachmentSettings()
OFF = AttachmentSettings(native="off")


@pytest.fixture
def vision(monkeypatch):
    calls = []
    answer = {"value": True}

    def fake(provider, *, use_responses_api=None, model_id=None):
        calls.append((provider, model_id))
        return answer["value"]

    monkeypatch.setattr("uagent.util_image.provider_allows_chat_vision", fake)
    return SimpleNamespace(calls=calls, answer=answer)


def _route(media_type="image/png", size=10, provider="claude", **kw):
    kw.setdefault("settings", AUTO)
    return routing.route_attachment(
        media_type=media_type, size=size, provider=provider, **kw
    )


@pytest.mark.parametrize(
    "media_type,kind",
    [
        ("image/png", "image"),
        ("application/pdf", "document"),
        ("audio/wav", "audio"),
        ("video/mp4", "video"),
        ("text/markdown", "text"),
        ("application/zip", "other"),
    ],
)
def test_media_kind(media_type, kind):
    assert routing.media_kind(media_type) == kind


def test_images_follow_the_existing_vision_gate(vision):
    assert _route(model="m1") == routing.NATIVE
    assert vision.calls == [("claude", "m1")]

    vision.answer["value"] = False
    assert _route() == routing.PATH


def test_native_off_sends_nothing_natively(vision):
    assert _route(settings=OFF) == routing.PATH
    assert vision.calls == []


def test_the_native_size_ceiling_applies(vision):
    small = AttachmentSettings(native_max_bytes=100)

    assert _route(size=100, settings=small) == routing.NATIVE
    assert _route(size=101, settings=small) == routing.PATH


def test_an_unknown_provider_gives_images_by_path(vision):
    assert _route(provider="") == routing.PATH


def test_non_image_kinds_go_by_path_without_an_adapter_entry():
    for media_type in ("application/pdf", "audio/wav", "video/mp4", "text/plain"):
        assert _route(media_type=media_type) == routing.PATH


def _table(max_bytes=0):
    return {
        "claude": {
            "document": routing.NativeInput(
                media_types=frozenset({"application/pdf"}), max_bytes=max_bytes
            )
        }
    }


@pytest.fixture
def capability(monkeypatch):
    state = {"cap": None}

    monkeypatch.setattr(
        "uagent.llmcapa_util.get_capability", lambda mid, prov: state["cap"]
    )
    monkeypatch.setattr("uagent.llmcapa_util.current_model", lambda prov: "m")
    return state


def _cap(file_input=True, mime_types=(), max_input_bytes=None):
    return SimpleNamespace(
        supports=lambda feature: file_input if feature == "file_input" else False,
        document=SimpleNamespace(
            input_mime_types=mime_types, max_input_bytes=max_input_bytes
        ),
    )


def test_a_document_goes_native_only_with_adapter_and_model_support(capability):
    capability["cap"] = _cap()

    assert _route("application/pdf", table=_table(), page_count=1) == routing.NATIVE
    # The adapter lacks the type, or the provider has no entry.
    assert _route("application/msword", table=_table()) == routing.PATH
    assert (
        _route("application/pdf", provider="openai", table=_table(), page_count=1)
        == routing.PATH
    )
    # A PDF also needs a known page count.
    assert _route("application/pdf", table=_table()) == routing.PATH


def test_an_unknown_model_gives_documents_by_path(capability):
    capability["cap"] = None

    assert _route("application/pdf", table=_table()) == routing.PATH


def test_llmcapa_limits_and_types_apply(capability):
    capability["cap"] = _cap(file_input=False)
    assert _route("application/pdf", table=_table()) == routing.PATH

    capability["cap"] = _cap(mime_types=("image/png",))
    assert _route("application/pdf", table=_table()) == routing.PATH

    capability["cap"] = _cap(max_input_bytes=5)
    assert _route("application/pdf", size=6, table=_table()) == routing.PATH
    assert (
        _route("application/pdf", size=5, table=_table(), page_count=1)
        == routing.NATIVE
    )


def test_the_adapter_size_limit_applies(capability):
    capability["cap"] = _cap()

    assert _route("application/pdf", size=11, table=_table(10)) == routing.PATH


def test_the_shipped_table():
    # Gemini / Vertex AI audio and video, Claude
    # PDF documents (#680 step 3) and Gemini API PDF documents (not Vertex
    # AI, whose PDF limits differ by model).
    # OpenAI PDFs use file parts / input_file; Astra videos use video_read.
    table = routing.ADAPTER_NATIVE_INPUTS
    assert set(table) == {"gemini", "vertexai", "claude", "openai"}
    assert set(table["gemini"]) == {"audio", "document", "video"}
    assert set(table["vertexai"]) == {"audio", "document", "video"}
    assert set(table["claude"]) == {"document"}
    assert set(table["openai"]) == {"document", "video"}
    for provider in ("claude", "gemini", "openai"):
        assert table[provider]["document"].media_types == frozenset({"application/pdf"})


def test_wildcard_media_types_match_their_major_type():
    entry = routing.NativeInput(media_types=frozenset({"audio/*"}))

    assert entry.accepts("audio/wav")
    assert not entry.accepts("video/mp4")


def test_gemini_audio_follows_llmcapa(capability):
    capability["cap"] = SimpleNamespace(
        supports=lambda feature: feature == "audio_input", document=None
    )
    assert _route("audio/wav", provider="gemini") == routing.NATIVE
    assert _route("audio/wav", provider="gemini", size=10_000_001) == routing.PATH
    assert _route("audio/wav", provider="claude") == routing.PATH

    capability["cap"] = None
    assert _route("audio/wav", provider="gemini") == routing.PATH


def test_gemini_video_follows_llmcapa_and_adapter_limit(capability):
    capability["cap"] = SimpleNamespace(
        supports=lambda feature: feature == "video_input", document=None
    )
    assert _route("video/mp4", provider="gemini") == routing.NATIVE
    assert _route("video/mp4", provider="vertexai") == routing.NATIVE
    assert _route("video/mp4", provider="gemini", size=10_000_001) == routing.PATH
    assert _route("video/mp4", provider="openai") == routing.PATH

    capability["cap"] = None
    assert _route("video/mp4", provider="gemini") == routing.PATH


def test_openai_video_read_is_limited_to_documented_model_and_responses(capability):
    capability["cap"] = SimpleNamespace(supports=lambda feature: False, document=None)
    assert (
        _route(
            "video/mp4",
            provider="openai",
            model="gpt-6.3-astra",
            use_responses_api=True,
        )
        == routing.NATIVE
    )
    assert (
        _route(
            "video/mp4",
            provider="openai",
            model="gpt-6-luna",
            use_responses_api=True,
        )
        == routing.PATH
    )
    assert (
        _route(
            "video/mp4",
            provider="openai",
            model="gpt-6.3-astra",
            use_responses_api=False,
        )
        == routing.PATH
    )


def test_native_file_attachments_include_model_supported_gemini_video(
    capability, tmp_path
):
    capability["cap"] = SimpleNamespace(
        supports=lambda feature: feature == "video_input", document=None
    )
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")

    entries = routing.native_file_attachments(
        [str(video)], provider="gemini", model="m", settings=AUTO
    )

    assert entries == [
        {
            "type": "file",
            "mime": "video/mp4",
            "name": "clip.mp4",
            "saved_path": str(video),
        }
    ]


# --- Claude PDF (#680 step 3) --------------------------------------------


def _pdf(pages=1):
    import io

    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pdf_page_count():
    assert routing.pdf_page_count(_pdf(3)) == 3
    assert routing.pdf_page_count(b"not a pdf") is None


def test_claude_takes_pdfs_natively_within_its_limits(capability):
    capability["cap"] = _cap()
    pdf = "application/pdf"

    assert _route(pdf, page_count=10) == routing.NATIVE
    # Pages unknown, over the limit, or the file over the adapter cap.
    assert _route(pdf, page_count=None) == routing.PATH
    assert _route(pdf, page_count=101) == routing.PATH
    assert _route(pdf, page_count=1, size=24 * 1024 * 1024 + 1) == routing.PATH
    # Only PDFs; other providers have no document entry.
    assert _route("application/msword", page_count=1) == routing.PATH
    assert _route(pdf, provider="azure", page_count=1) == routing.PATH


def test_claude_pdfs_follow_llmcapa(capability):
    capability["cap"] = _cap(file_input=False)
    assert _route("application/pdf", page_count=1) == routing.PATH

    capability["cap"] = None
    assert _route("application/pdf", page_count=1) == routing.PATH


def test_gemini_takes_pdfs_natively_within_its_limits(capability):
    capability["cap"] = _cap()
    pdf = "application/pdf"

    assert _route(pdf, provider="gemini", page_count=1000) == routing.NATIVE
    assert _route(pdf, provider="gemini", page_count=1001) == routing.PATH
    assert _route(pdf, provider="gemini", page_count=None) == routing.PATH
    size = 32 * 1024 * 1024 + 1
    assert _route(pdf, provider="gemini", page_count=1, size=size) == routing.PATH


def test_vertex_ai_takes_pdfs_only_for_text_gemini_models(capability):
    pdf = "application/pdf"

    def cap(outputs, file_input=True):
        found = _cap(file_input=file_input, mime_types=(pdf,))
        found.output_modalities = outputs
        return found

    def route(model="gemini-2.5-pro", page_count=1, **kw):
        return _route(
            pdf, provider="vertexai", model=model, page_count=page_count, **kw
        )

    capability["cap"] = cap(("text",))
    assert route(page_count=1000) == routing.NATIVE
    assert route(page_count=1001) == routing.PATH
    assert route(page_count=None) == routing.PATH
    assert route(size=14 * 1024 * 1024) == routing.NATIVE
    assert route(size=14 * 1024 * 1024 + 1) == routing.PATH
    assert route(model="claude-opus-5") == routing.PATH
    # An image model may take no more than 3 pages.
    capability["cap"] = cap(("text", "image"))
    assert route(model="gemini-2.5-flash-image") == routing.PATH
    capability["cap"] = cap(("text",), file_input=False)
    assert route() == routing.PATH
    capability["cap"] = None
    assert route(model="gemini-99-new") == routing.PATH


def test_openai_takes_pdfs_up_to_32_mib_with_a_known_page_count(capability):
    capability["cap"] = _cap()
    pdf = "application/pdf"

    # No page limit is documented, but the page count must be known.
    assert _route(pdf, provider="openai", page_count=5000) == routing.NATIVE
    assert _route(pdf, provider="openai", page_count=None) == routing.PATH
    size = 32 * 1024 * 1024 + 1
    assert _route(pdf, provider="openai", page_count=1, size=size) == routing.PATH
    assert _route(pdf, provider="azure", page_count=1) == routing.PATH


def _pdf_att(pages, data="JVBERi0xLjQK", **extra):
    return dict(
        {
            "type": "file",
            "mime": "application/pdf",
            "data_url": "data:application/pdf;base64," + data,
            "pages": pages,
        },
        **extra,
    )


def test_pdf_attachment_data_needs_a_routed_pdf():
    assert routing.pdf_attachment_data(_pdf_att(2)) == ("JVBERi0xLjQK", 2)
    assert routing.pdf_attachment_data(_pdf_att(2, native=False)) is None
    assert routing.pdf_attachment_data(_pdf_att(None)) is None
    assert routing.pdf_attachment_data(_pdf_att(True)) is None
    assert routing.pdf_attachment_data(dict(_pdf_att(1), mime="image/png")) is None
    assert routing.pdf_attachment_data(dict(_pdf_att(1), data_url="x")) is None


def test_request_pdf_allowance_keeps_the_newest_within_budget():
    old, mid, new = _pdf_att(6), _pdf_att(5), _pdf_att(3)
    messages = [
        {"role": "user", "attachments": [old]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "attachments": [mid, new]},
    ]

    allowed = routing.request_pdf_allowance(messages, page_budget=10, byte_budget=1024)
    assert allowed == {id(mid), id(new)}
    # The size budget counts the decoded bytes (9 here per PDF).
    allowed = routing.request_pdf_allowance(messages, page_budget=100, byte_budget=9)
    assert allowed == {id(new)}


def test_native_file_attachments_carry_a_pdf_data_url(capability, tmp_path):
    import base64

    capability["cap"] = _cap()
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(_pdf(2))
    other = tmp_path / "notes.txt"
    other.write_text("x")

    entries = routing.native_file_attachments(
        [str(pdf), str(other), str(tmp_path / "missing.pdf")],
        provider="claude",
        model="claude-opus-5-5",
        settings=AUTO,
    )

    (entry,) = entries
    assert entry["mime"] == "application/pdf"
    assert entry["pages"] == 2
    assert entry["saved_path"] == str(pdf)
    assert entry["data_url"] == "data:application/pdf;base64," + (
        base64.b64encode(pdf.read_bytes()).decode()
    )


def test_native_file_attachments_skip_files_routed_to_the_path(capability, tmp_path):
    capability["cap"] = _cap()
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(_pdf(1))

    assert (
        routing.native_file_attachments([str(pdf)], provider="claude", settings=OFF)
        == []
    )
    assert routing.native_file_attachments([str(pdf)], provider="azure") == []


# --- PDF page limit (UAGENT_ATTACHMENT_NATIVE_MAX_PAGES) ---------------------


def _pages_cap(max_pages=None):
    return SimpleNamespace(
        supports=lambda feature: feature == "file_input",
        document=SimpleNamespace(
            input_mime_types=(), max_input_bytes=None, max_pages=max_pages
        ),
    )


def _settings(pages):
    from uagent.runtime.attachment_settings import AttachmentSettings

    return AttachmentSettings(native_max_pages=pages)


@pytest.mark.parametrize(
    "provider,model_pages,setting,expected",
    [
        # No setting: each adapter's default, whatever the model allows.
        ("claude", 600, 0, 100),
        ("gemini", 1000, 0, 1000),
        ("openai", None, 0, 0),
        # A setting raises Claude up to the model's own limit ...
        ("claude", 600, 300, 300),
        ("claude", 600, 900, 600),
        # ... but not past a smaller model's limit, nor past the adapter's
        # default when llmcapa does not know the model.
        ("claude", 100, 600, 100),
        ("claude", None, 600, 100),
        # A setting lowers the others; OpenAI documents no limit.
        ("gemini", 1000, 50, 50),
        ("openai", None, 200, 200),
        ("vertexai", None, 0, 1000),
    ],
)
def test_pdf_page_limit(capability, provider, model_pages, setting, expected):
    capability["cap"] = _pages_cap(model_pages)

    assert routing.pdf_page_limit(provider, "m", settings=_settings(setting)) == (
        expected
    )


def test_route_and_request_budget_follow_the_page_setting(capability, monkeypatch):
    capability["cap"] = _pages_cap(600)
    pdf = "application/pdf"
    raised = _settings(600)

    def route(pages, settings=None):
        return routing.route_attachment(
            media_type=pdf,
            size=1000,
            provider="claude",
            model="m",
            page_count=pages,
            settings=settings,
        )

    monkeypatch.delenv("UAGENT_ATTACHMENT_NATIVE_MAX_PAGES", raising=False)
    assert route(300) == routing.PATH
    assert routing.request_pdf_budget("claude", "m")[0] == 100

    assert route(300, raised) == routing.NATIVE
    assert route(601, raised) == routing.PATH
    monkeypatch.setenv("UAGENT_ATTACHMENT_NATIVE_MAX_PAGES", "600")
    assert routing.request_pdf_budget("claude", "m")[0] == 600
    # Two 300-page PDFs fit the raised budget, newest first.
    older, newer = _pdf_att(300), _pdf_att(300, data="JVBERi0xLjUK")
    third = _pdf_att(10, data="JVBERi0xLjYK")
    messages = [{"role": "user", "attachments": [older, newer, third]}]
    allowed = routing.request_pdf_allowance_for(messages, "claude", "m")
    assert allowed == {id(newer), id(third)}


# --- OpenAI documents: Responses API only ------------------------------------

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def test_openai_documents_go_natively_only_on_the_responses_api(
    capability, monkeypatch
):
    capability["cap"] = _cap()

    def route(responses):
        return routing.route_attachment(
            media_type=DOCX,
            size=1000,
            provider="openai",
            model="m",
            use_responses_api=responses,
        )

    assert route(True) == routing.NATIVE
    assert route(False) == routing.PATH
    # Unknown transport: the next round's is predicted.
    monkeypatch.setattr(routing, "responses_transport", lambda prov, model: True)
    assert route(None) == routing.NATIVE
    monkeypatch.setattr(routing, "responses_transport", lambda prov, model: False)
    assert route(None) == routing.PATH
    # Other providers do not take Office documents.
    assert (
        routing.route_attachment(
            media_type=DOCX,
            size=1000,
            provider="claude",
            model="m",
            use_responses_api=True,
        )
        == routing.PATH
    )
    # llmcapa still has to list the type when it lists types.
    capability["cap"] = _cap(mime_types=("application/pdf",))
    assert route(True) == routing.PATH


def test_document_attachment_data():
    pdf = _pdf_att(3)
    docx = {
        "type": "file",
        "mime": DOCX,
        "data_url": f"data:{DOCX};base64,UEsDBA==",
    }

    assert routing.document_attachment_data(pdf)[1:] == (3, "application/pdf")
    assert routing.document_attachment_data(docx) == ("UEsDBA==", None, DOCX)
    assert routing.document_attachment_data(dict(docx, native=False)) is None
    assert routing.document_attachment_data(dict(docx, mime="text/plain")) is None
    assert routing.document_attachment_data(dict(docx, data_url="x")) is None


def test_native_file_attachments_carry_a_document_data_url(
    capability, monkeypatch, tmp_path
):
    capability["cap"] = _cap()
    path = tmp_path / "plan.docx"
    path.write_bytes(b"PK\x03\x04")
    monkeypatch.setattr("mimetypes.guess_type", lambda p, strict=True: (DOCX, None))

    (entry,) = routing.native_file_attachments(
        [str(path)], provider="openai", model="m", use_responses_api=True
    )

    assert entry["mime"] == DOCX
    assert entry["data_url"] == f"data:{DOCX};base64,UEsDBA=="
    assert "pages" not in entry
    assert (
        routing.native_file_attachments(
            [str(path)], provider="openai", model="m", use_responses_api=False
        )
        == []
    )


@pytest.mark.parametrize(
    "env,explicit,auto,expected",
    [
        ("1", True, False, True),
        ("true", False, True, False),
        ("0", True, True, False),
        ("off", True, True, False),
        ("", False, True, True),
        ("", True, False, False),
    ],
)
def test_responses_transport_selected(monkeypatch, env, explicit, auto, expected):
    from uagent.runtime import capability_resolver as cr

    monkeypatch.setenv("UAGENT_RESPONSES", env)
    monkeypatch.setattr(cr, "responses_api_explicit_enabled", lambda *a, **k: explicit)
    monkeypatch.setattr(cr, "responses_api_auto_enabled", lambda *a, **k: auto)

    assert cr.responses_transport_selected("openai", "m") is expected
