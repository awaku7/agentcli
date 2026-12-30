"""Image / multimodal message helpers (moved from util_tools.py)."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .env_utils import env_get
from .i18n import _

# Default translation function used when core.tr is not provided.
tr = _
tr_ = _

_IMAGE_PATH_RE = re.compile(
    r"(?P<path>(?:[A-Za-z]:\\|\\\\|\.\/|\.\\)?(?:\"[^\"]+\"|'[^']+'|[^\s\"']+\.(?:png|jpg|jpeg|gif|webp|bmp|tif|tiff)))",
    re.IGNORECASE,
)


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg"}


def _image_type_of(data: bytes) -> str | None:
    """The media type of the common Web image formats, from the content."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_valid_image_file(path: str) -> bool:
    """Return True only for an existing file with a matching image signature."""
    try:
        p = Path(os.path.expandvars(os.path.expanduser(str(path))))
        if not p.is_file() or p.suffix.lower() not in _IMAGE_EXTENSIONS:
            return False
        with p.open("rb") as f:
            header = f.read(32)
        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            return True
        if header.startswith(b"\xff\xd8\xff"):
            return True
        if header.startswith((b"GIF87a", b"GIF89a")):
            return True
        if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
            return True
        if p.suffix.lower() == ".bmp" and header.startswith(b"BM"):
            return True
        if p.suffix.lower() in {".tif", ".tiff"} and header[:4] in {
            b"II*\x00",
            b"MM\x00*",
            b"II+\x00",
            b"MM\x00+",
        }:
            return True
    except (OSError, ValueError, TypeError):
        pass
    return False


def media_file_to_data_url(path: str, *, max_bytes: int = 50_000_000) -> str:
    """Convert a local media file to a bounded base64 data URL."""
    p = Path(str(path))
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"media file not found: {path}")
    if p.stat().st_size > max_bytes:
        raise ValueError(f"media file exceeds {max_bytes} bytes: {path}")
    mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
    data = p.read_bytes()
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def extract_image_paths(text: str) -> list[str]:
    """テキストから画像ファイルっぽいパスを抽出（ゆるめ）。"""
    if not text:
        return []

    # JSONっぽい出力に備えて先に余計な記号を軽く剥がす
    cleaned = text.replace("\r", "")

    paths: list[str] = []
    for m in _IMAGE_PATH_RE.finditer(cleaned):
        p = m.group("path")
        if not p:
            continue

        # 末尾に句読点などが付くケースの除去（例: "/a.png,")
        p = p.rstrip(',.;:)]}>"')
        p = p.lstrip('"')

        # 拡張子だけでなく、存在・実体（マジックバイト）も確認する。
        # 診断中に列挙された .py/.xml/.log 等を画像として扱わない。
        if is_valid_image_file(p) and p not in paths:
            paths.append(p)

    return paths


def extract_video_paths(text: str) -> list[str]:
    """Extract existing local video paths from user text by extension."""
    if not text:
        return []
    return [
        path
        for path in extract_file_paths(text)
        if Path(path).suffix.lower() in _VIDEO_EXTENSIONS
    ]


# A quoted path opens at a token boundary and closes before one, so the
# apostrophe in "don't" or "what's" is never taken for a quote.
_QUOTED_OR_BARE_PATH_RE = re.compile(
    r"(?:(?<![^\s(\[])\"([^\"]+)\"(?=$|[\s,.;:)\]])"
    r"|(?<![^\s(\[])'([^']+)'(?=$|[\s,.;:)\]])"
    r"|([^\s\"'<>]+))"
)


def extract_file_paths(text: str) -> list[str]:
    """Existing local files named in user text, in order, without repeats.

    A path may be quoted (for one with spaces) or bare; trailing
    punctuation is stripped. Images and videos are not excluded here: the
    caller decides which kinds it handles.
    """
    if not text:
        return []
    paths: list[str] = []
    for match in _QUOTED_OR_BARE_PATH_RE.finditer(text):
        token = next(group for group in match.groups() if group is not None)
        candidate = token.rstrip(",.;:)]}>").lstrip("([{<").strip()
        if not candidate:
            continue
        expanded = os.path.abspath(os.path.expandvars(os.path.expanduser(candidate)))
        if os.path.isfile(expanded) and expanded not in paths:
            paths.append(expanded)
    return paths


def open_image_with_default_app(path: str) -> bool:
    """Windows の既定アプリでファイルを開く。成功/失敗を返す。"""
    try:
        expanded = os.path.expandvars(os.path.expanduser(path))
        abspath = os.path.abspath(expanded)

        if not os.path.exists(abspath):
            return False

        # Windows は os.startfile が最も直接的。
        if os.name == "nt" and hasattr(os, "startfile"):
            os.startfile(abspath)  # type: ignore[attr-defined]
            return True

        # フォールバック。
        subprocess.Popen(
            ["xdg-open", abspath],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


_CLI_IMAGE_RESULT_TOOLS = frozenset(
    {
        "bluesky",
        "forecast",
        "generate_image",
        "generate_qr_code",
        "img2img",
        "usb_camera",
    }
)
_CLI_AUDIO_RESULT_TOOLS = frozenset({"audio_speech"})
_IMAGE_RESULT_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
)
_AUDIO_RESULT_EXTENSIONS = frozenset(
    {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".webm"}
)


def present_cli_tool_result(tool_name: str, tool_result: str) -> None:
    """Open selected tool-created media in the CLI host after tool completion.

    Tool implementations only return artifacts. GUI, Web, A2A, and test
    frontends do not install this callback and therefore never launch a local
    desktop application as a side effect of running a tool.
    """
    non_interactive = (env_get("UAGENT_NON_INTERACTIVE") or "").strip().lower()
    if non_interactive in {"1", "true", "yes", "on"}:
        return

    name = str(tool_name or "").strip().lower()
    if name in _CLI_IMAGE_RESULT_TOOLS:
        media_kind = "image"
        open_setting = "UAGENT_IMAGE_OPEN"
        allowed_extensions = _IMAGE_RESULT_EXTENSIONS
    elif name in _CLI_AUDIO_RESULT_TOOLS:
        media_kind = "audio"
        open_setting = "UAGENT_AUDIO_OPEN"
        allowed_extensions = _AUDIO_RESULT_EXTENSIONS
    else:
        return

    open_flag = (env_get(open_setting) or "").strip().lower()
    if open_flag in {"0", "false", "no", "off"}:
        return

    raw_result = str(tool_result)
    try:
        parsed = json.loads(raw_result)
    except (TypeError, ValueError, json.JSONDecodeError):
        head, separator, tail = raw_result.partition("\n")
        if not separator or not head.lstrip().startswith("[INFO]"):
            return
        try:
            parsed = json.loads(tail)
        except (TypeError, ValueError, json.JSONDecodeError):
            return
    if not isinstance(parsed, dict) or parsed.get("ok") is False:
        return

    payload = parsed.get("d")
    if not isinstance(payload, dict):
        payload = parsed.get("data")
    if not isinstance(payload, dict):
        payload = parsed

    candidates: list[str] = []
    attachments = payload.get("attachments")
    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            attachment_type = str(
                attachment.get("type") or attachment.get("mime") or ""
            ).lower()
            if attachment_type and not attachment_type.startswith(media_kind):
                continue
            candidate = (
                attachment.get("saved_path")
                or attachment.get("path")
                or attachment.get("file_path")
            )
            if isinstance(candidate, str) and candidate:
                candidates.append(candidate)

    for key in ("saved_files", "saved_path", "path", "plot"):
        value = payload.get(key)
        values = value if isinstance(value, list) else [value]
        candidates.extend(item for item in values if isinstance(item, str) and item)

    seen: set[str] = set()
    for candidate in candidates:
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(candidate)))
        if path in seen or Path(path).suffix.lower() not in allowed_extensions:
            continue
        seen.add(path)
        if Path(path).is_file():
            open_image_with_default_app(path)


def image_file_to_data_url(path: str, *, max_bytes: int = 10_000_000) -> str:
    """Convert a local image file to a data URL (base64).

    Safety:
    - Enforces max_bytes to avoid huge payloads.
    - Requires that the file exists and is a file.

    Returns:
      data:<mime>;base64,<payload>
    """

    p = Path(str(path))
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(tr("image file not found: %(path)s") % {"path": path})

    size = p.stat().st_size
    if size > int(max_bytes):
        raise ValueError(
            tr("image file too large: %(size)d bytes (limit=%(max)d)")
            % {"size": size, "max": max_bytes}
        )

    mt, mime_subtype = mimetypes.guess_type(str(p))
    data = p.read_bytes()
    # The content decides: a file can have a wrong extension or none, and
    # providers refuse an image that is sent under another type.
    mime_type = _image_type_of(data) or mt or "application/octet-stream"
    b64 = base64.b64encode(data).decode("ascii")
    return f"data:{mime_type};base64,{b64}"


def _messages_route(provider: str) -> bool:
    """Whether ``provider`` will run on an Anthropic Messages endpoint."""
    try:
        from .runtime.tool_discovery import provider_messages_api_enabled

        return provider_messages_api_enabled(provider)
    except Exception:
        return False


def _converse_route(provider: str) -> bool:
    """Whether ``provider`` will run on the Bedrock Converse endpoint."""
    try:
        from .runtime.tool_discovery import provider_converse_api_enabled

        return provider_converse_api_enabled(provider)
    except Exception:
        return False


def provider_allows_chat_vision(
    provider: str,
    *,
    use_responses_api: bool | None = None,
    model_id: str | None = None,
) -> bool:
    """Return True if main-chat image auto-attach is allowed for this provider.

    Provider transport metadata identifies providers that can carry image
    content on the chat path without requiring UAGENT_RESPONSES. Other
    RESPONSES_PROVIDERS still need Responses enabled.

    When ``model_id`` is given (or resolvable from env) and llmcapa knows the
    model, vision/image-input support is required in addition to provider gating.
    Unknown models keep the provider-level allow decision.
    """
    from .providers.provider_caps import (
        DEFAULT_PROVIDER_REGISTRY,
        RESPONSES_PROVIDERS,
    )
    from .llmcapa_util import supports_vision, current_model

    prov = (provider or "").strip().lower()
    if use_responses_api is None:
        use_responses_api = (env_get("UAGENT_RESPONSES") or "").strip().lower() in (
            "1",
            "true",
        )

    provider_spec = DEFAULT_PROVIDER_REGISTRY.resolve(prov)
    if provider_spec.name == "muse_inference":
        # The served checkpoint decides, not the model name in the catalog.
        from .providers.llm_muse_inference import muse_inference_max_images

        return muse_inference_max_images() > 0
    if _messages_route(prov) or _converse_route(prov):
        # Anthropic Messages routes (Claude, and the opt-in Bedrock /
        # OpenRouter / DeepSeek Messages endpoints) carry images as
        # image_url parts the Messages adapter turns into image blocks,
        # regardless of the global Responses flag. The Bedrock Converse
        # route does the same through its own image blocks.
        provider_ok = True
    elif provider_spec.chat_vision_format is not None:
        provider_ok = True
    else:
        provider_ok = bool(use_responses_api) and prov in RESPONSES_PROVIDERS
    if not provider_ok:
        return False

    mid = (model_id or "").strip() or current_model(prov)
    if not mid:
        return True
    vision = supports_vision(mid, prov, default=None)
    if vision is None:
        return True
    return bool(vision)


def build_multimodal_user_message(
    text: str,
    image_paths: list[str],
    *,
    video_paths: list[str] | None = None,
    provider: str,
    use_responses_api: bool | None = None,
    max_bytes: int = 10_000_000,
) -> dict[str, Any]:
    """Build a user message with embedded local images for the given provider.

    Formats by provider path:
    - gemini/vertexai: content stays a string; images go in attachments
    - Responses API: input_image parts (image_url as string data URL)
    - Chat Completions / Claude / Grok: image_url parts (image_url as {url})

    Without images or videos the content is the plain text.
    """
    from .providers.provider_caps import RESPONSES_PROVIDERS

    prov = (provider or "").strip().lower()
    if use_responses_api is None:
        use_responses_api = (env_get("UAGENT_RESPONSES") or "").strip().lower() in (
            "1",
            "true",
        )

    text_s = text if isinstance(text, str) else ("" if text is None else str(text))
    paths = [p for p in (image_paths or []) if isinstance(p, str) and p.strip()]
    video_paths = [p for p in (video_paths or []) if isinstance(p, str) and p.strip()]

    # Video input is currently supported only by OpenAI-compatible llama-server
    # chat templates. Callers must gate it with the model's video capability.
    if video_paths and prov != "llama_cpp":
        video_paths = []

    # Gemini / Vertex AI: provider layer only reads message["attachments"].
    if prov in ("gemini", "vertexai"):
        attachments: list[dict[str, Any]] = []
        warn_bits: list[str] = []
        for path in paths:
            try:
                data_url = image_file_to_data_url(path, max_bytes=max_bytes)
                attachments.append(
                    {
                        "type": "image",
                        "data_url": data_url,
                        "path": path,
                        "saved_path": path,
                    }
                )
            except Exception as e:
                warn_bits.append(
                    "[WARN] "
                    + (
                        tr("Failed to attach image: %(path)s (%(etype)s: %(err)s)")
                        % {
                            "path": path,
                            "etype": type(e).__name__,
                            "err": e,
                        }
                    )
                )
        content = text_s
        if warn_bits:
            sep = "\n\n"
            nl = "\n"
            content = (content.rstrip() + sep if content else "") + nl.join(warn_bits)
        msg: dict[str, Any] = {"role": "user", "content": content}
        if attachments:
            msg["attachments"] = attachments
        return msg

    if not paths and not video_paths:
        return {"role": "user", "content": text_s}

    use_responses_parts = (
        bool(use_responses_api)
        and prov in RESPONSES_PROVIDERS
        and not _messages_route(prov)
    )
    parts: list[dict[str, Any]] = [{"type": "text", "text": text_s}]
    for path in paths:
        try:
            data_url = image_file_to_data_url(path, max_bytes=max_bytes)
            if use_responses_parts:
                # Responses API expects input_image with image_url as a string.
                parts.append({"type": "input_image", "image_url": data_url})
            else:
                # Chat Completions / Claude / Grok multimodal shape.
                parts.append({"type": "image_url", "image_url": {"url": data_url}})
        except Exception as e:
            parts.append(
                {
                    "type": "text",
                    "text": "[WARN] "
                    + (
                        tr("Failed to attach image: %(path)s (%(etype)s: %(err)s)")
                        % {
                            "path": path,
                            "etype": type(e).__name__,
                            "err": e,
                        }
                    ),
                }
            )
    for path in video_paths:
        try:
            data_url = media_file_to_data_url(path, max_bytes=50_000_000)
            parts.append(
                {
                    "type": "input_video",
                    "input_video": {"url": data_url},
                }
            )
        except Exception as e:
            parts.append(
                {
                    "type": "text",
                    "text": "[WARN] "
                    + (
                        tr("Failed to attach video: %(path)s (%(etype)s: %(err)s)")
                        % {
                            "path": path,
                            "etype": type(e).__name__,
                            "err": e,
                        }
                    ),
                }
            )
    return {"role": "user", "content": parts}


def try_open_images_from_text(text: str) -> None:
    """Deprecated no-op: assistant-text image auto-open was removed."""
    return
