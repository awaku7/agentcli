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

    assert _route("application/pdf", table=_table()) == routing.NATIVE
    # The adapter lacks the type, or the provider has no entry.
    assert _route("application/msword", table=_table()) == routing.PATH
    assert _route("application/pdf", provider="openai", table=_table()) == routing.PATH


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
    assert _route("application/pdf", size=5, table=_table()) == routing.NATIVE


def test_the_adapter_size_limit_applies(capability):
    capability["cap"] = _cap()

    assert _route("application/pdf", size=11, table=_table(10)) == routing.PATH


def test_the_shipped_table_lists_only_what_adapters_already_send():
    # Step 1 of #680 adds no new native delivery: the table records the
    # Gemini / Vertex AI audio parts that adapter already builds.
    assert set(routing.ADAPTER_NATIVE_INPUTS) == {"gemini", "vertexai"}
    for kinds in routing.ADAPTER_NATIVE_INPUTS.values():
        assert set(kinds) == {"audio"}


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
