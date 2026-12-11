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
natively (Gemini / Vertex AI audio); further pairs are added one at a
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

_DOCUMENT_TYPES = frozenset(
    {
        "application/pdf",
        "application/msword",
        "application/rtf",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
)


@dataclass(frozen=True)
class NativeInput:
    """What one adapter can send natively for one kind of attachment.

    ``media_types`` holds exact types or ``type/*`` wildcards.
    """

    media_types: frozenset[str]
    max_bytes: int = 0  # 0 = no adapter-side limit

    def accepts(self, media_type: str) -> bool:
        if media_type in self.media_types:
            return True
        major = media_type.split("/", 1)[0]
        return f"{major}/*" in self.media_types


# provider -> kind -> NativeInput.  Images are not listed: their
# transport is the provider registry's chat-vision format.  Entries
# record what an adapter already sends natively today: the Gemini /
# Vertex AI adapter turns audio attachments into inline parts
# (providers/llm_gemini.py, files read from disk up to 10 MB).
_GEMINI_AUDIO = NativeInput(media_types=frozenset({"audio/*"}), max_bytes=10_000_000)
ADAPTER_NATIVE_INPUTS: dict[str, dict[str, NativeInput]] = {
    "gemini": {"audio": _GEMINI_AUDIO},
    "vertexai": {"audio": _GEMINI_AUDIO},
}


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


def route_attachment(
    *,
    media_type: str,
    size: int,
    provider: str,
    model: str | None = None,
    use_responses_api: bool | None = None,
    settings: AttachmentSettings | None = None,
    table: Mapping[str, Mapping[str, NativeInput]] | None = None,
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
    if entry is None or not entry.accepts(mt):
        return PATH
    if entry.max_bytes and size > entry.max_bytes:
        return PATH
    if _model_supports(kind, mt, size, model, prov) is not True:
        return PATH
    return NATIVE
