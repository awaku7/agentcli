# -*- coding: utf-8 -*-
"""img2img tool

Purpose:
- Edit an input image with a text prompt and save the result as PNG.
- Optional mask support for partial replacement.

Supported:
- provider: UAGENT_IMG_EDIT_PROVIDER (fallback: UAGENT_PROVIDER)
- model/deployment: UAGENT_<PROVIDER>_IMG_EDIT_DEPNAME
  Fallback to UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME when EDIT_DEPNAME is not set.

Notes:
- Designed as a lightweight img2img wrapper for OpenAI / Azure OpenAI image edit APIs.
- Gemini / Vertex AI are supported for image+prompt editing.
- Mask editing is supported only for OpenAI / Azure OpenAI in this tool.
- Streaming is supported only for OpenAI / Azure OpenAI in this tool. Other
  providers edit without streaming and report that in the result's warnings.
"""

from __future__ import annotations

import base64
import json
import io
import os
import ssl
import sys
import time
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from ..auth.provider_credentials import require_env_key_allowed
from ..env_utils import env_get
from ..image_defaults import default_image_model
from ..image_output import (
    image_extension as _image_extension,
    image_mime as _image_mime,
    normalize_output_format as _normalize_output_format,
)
from ..image_stream import read_image_stream
from ..runtime.tool_execution_result import ToolExecutionText
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


def _meta_debug_log(message: str) -> None:
    """Log Meta img2img routing only when image debug is opted in."""
    if (env_get("UAGENT_IMG_GENERATE_DEBUG") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        print(message, file=sys.stderr, flush=True)


BUSY_LABEL = True
STATUS_LABEL = "tool:img2img"


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "function": {
        "name": "img2img",
        "description": _(
            "tool.description",
            default=(
                "Edit an input image using a text prompt, save the result as a PNG, and return the saved path."
            ),
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "img2img",
                "img2img",
            ],
        ),
        "x_search_terms_en": [
            "img2img",
            "img2img",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "img": {
                    "type": "string",
                    "description": _(
                        "param.img.description",
                        default="Path to the source image to edit.",
                    ),
                },
                "prompt": {
                    "type": "string",
                    "description": _(
                        "param.prompt.description",
                        default="Instructions for how to edit the image.",
                    ),
                },
                "mask_path": {
                    "type": "string",
                    "description": _(
                        "param.mask_path.description",
                        default=(
                            "Optional path to a mask image. Transparent areas are treated as editable in many APIs."
                        ),
                    ),
                },
                "size": {
                    "type": "string",
                    "description": _(
                        "param.size.description",
                        default="Image size.",
                    ),
                    "default": "1024x1024",
                },
                "n": {
                    "type": "integer",
                    "description": _(
                        "param.n.description",
                        default="Image count.",
                    ),
                    "default": 1,
                    "minimum": 1,
                    "maximum": 10,
                },
                "output_dir": {
                    "type": "string",
                    "description": _(
                        "param.output_dir.description",
                        default=(
                            "Directory to save images (relative or absolute). Defaults to outputs/image_generations if omitted."
                        ),
                    ),
                },
                "prefix": {
                    "type": "string",
                    "description": _(
                        "param.prefix.description",
                        default="Prefix for the saved filename (optional).",
                    ),
                    "default": "img2img",
                },
                "quality": {
                    "type": "string",
                    "enum": [
                        "auto",
                        "low",
                        "medium",
                        "high",
                        "xhigh",
                        "max",
                        "standard",
                        "hd",
                    ],
                    "description": _(
                        "param.quality.description",
                        default="Image quality. GPT: auto/low/medium/high, DALL-E: standard/hd.",
                    ),
                },
                "background": {
                    "type": "string",
                    "enum": ["auto", "transparent", "opaque"],
                    "description": _(
                        "param.background.description",
                        default="Image background: auto/transparent/opaque.",
                    ),
                },
                "output_format": {
                    "type": "string",
                    "enum": ["png", "jpeg", "webp"],
                    "description": _(
                        "param.output_format.description",
                        default="Output image format: png, jpeg, or webp.",
                    ),
                    "default": "png",
                },
                "output_compression": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 100,
                    "description": _(
                        "param.output_compression.description",
                        default="Output compression level (0-100). Only valid for jpeg/webp.",
                    ),
                },
                "stream": {
                    "type": "boolean",
                    "description": _(
                        "param.stream.description",
                        default="Request streaming image generation when supported by the model.",
                    ),
                    "default": False,
                },
                "partial_images": {
                    "type": "integer",
                    "minimum": 1,
                    "description": _(
                        "param.partial_images.description",
                        default="Number of partial images for streaming.",
                    ),
                },
            },
            "required": ["img", "prompt"],
        },
    },
}


class _StatusSpinner:
    def __init__(self, cb: Any, base_label: str) -> None:
        self._cb = cb
        self._base_label = base_label

    def start(self) -> None:
        if not self._cb or not getattr(self._cb, "set_status", None):
            return
        try:
            self._cb.set_status(True, self._base_label)
        except Exception:
            pass

    def stop(self) -> None:
        pass


def _msg(key: str, default: str, **kwargs: Any) -> str:
    return _(key, default=default).format(**kwargs)


def _env_first(keys: list[str], *, required: bool = False, default: str = "") -> str:
    for k in keys:
        v = (env_get(k) or "").strip()
        if v:
            require_env_key_allowed(k)
            return v
    if required:
        raise RuntimeError(
            _msg(
                "err.required_env_vars_missing",
                "required env var is missing (tried: {keys})",
                keys=", ".join(keys),
            )
        )
    return default


def _img_env(
    provider: str, mode: str, name: str, *, required: bool, default: str = ""
) -> str:
    p = provider.strip().upper()
    m = mode.strip().upper()
    n = name.strip().upper()
    keys = [f"UAGENT_{p}_IMG_{m}_{n}", f"UAGENT_{p}_{n}"]
    return _env_first(keys, required=required, default=default)


def _provider() -> str:
    # 1. Try dedicated env vars
    p = (
        (
            env_get("UAGENT_IMG_EDIT_PROVIDER")
            or env_get("UAGENT_IMG_GENERATE_PROVIDER")
            or ""
        )
        .strip()
        .lower()
    )
    if p:
        return p

    # 2. Try global detect_provider logic
    try:
        from ..providers.util_providers import detect_provider

        p = detect_provider().lower()
    except Exception:
        # 3. Fallback to common env var or default
        p = (env_get("UAGENT_PROVIDER") or "openai").strip().lower()

    if p not in ("openai", "azure", "gemini", "vertexai", "meta"):
        # If global detection returned something else (e.g. bedrock), fallback to openai for this tool
        return "openai"
    return p


def _ssl_verify_enabled() -> bool:
    v = (env_get("UAGENT_SSL_VERIFY") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def _urlopen_kwargs() -> dict[str, Any]:
    if _ssl_verify_enabled():
        return {}
    return {"context": ssl._create_unverified_context()}


def _ensure_dir(p: str) -> str:
    p2 = os.path.expanduser(p)
    os.makedirs(p2, exist_ok=True)
    return p2


def _is_gpt_image_model(image_model: str) -> bool:
    return image_model.strip().lower().startswith("gpt-image-")


def _save_many(
    outdir: str,
    prefix: str,
    ts: str,
    b64_list: list[str],
    output_format: str = "png",
) -> list[str]:
    saved: list[str] = []
    ext = _image_extension(output_format)
    for i, b64 in enumerate(b64_list):
        fn = (
            f"{prefix}_{ts}_{i + 1}.{ext}"
            if len(b64_list) > 1
            else f"{prefix}_{ts}.{ext}"
        )
        out_path = os.path.join(outdir, fn)
        raw = base64.b64decode(b64)
        output = raw
        if out_path.lower().endswith(".png"):
            try:
                from PIL import Image

                with Image.open(io.BytesIO(raw)) as image:
                    if (image.format or "").upper() != "PNG":
                        if image.mode not in ("RGB", "RGBA"):
                            image = image.convert(
                                "RGBA" if "A" in image.getbands() else "RGB"
                            )
                        buf = io.BytesIO()
                        image.save(buf, format="PNG")
                        output = buf.getvalue()
            except Exception:
                pass
        with open(out_path, "wb") as f:
            f.write(output)
        saved.append(out_path)
    return saved


def _download_to_png(url: str, out_path: str) -> None:
    req = Request(url, headers={"User-Agent": "img2img_tool"})
    with urlopen(req, **_urlopen_kwargs()) as resp:
        raw = resp.read()
    with open(out_path, "wb") as f:
        f.write(raw)


def _make_client(provider: str):
    try:
        from openai import AzureOpenAI, OpenAI
    except Exception as exc:
        raise RuntimeError(
            _msg(
                "err.openai_import",
                "Failed to import openai package: {err}",
                err=repr(exc),
            )
        )

    if provider == "azure":
        base_url = _img_env("azure", "edit", "base_url", required=True).rstrip("/")
        api_key = _img_env("azure", "edit", "api_key", required=True)
        api_version = _img_env("azure", "edit", "api_version", required=True)
        try:
            return AzureOpenAI(
                azure_endpoint=base_url,
                api_key=api_key,
                api_version=api_version,
            )
        except TypeError:
            return AzureOpenAI(
                azure_endpoint=base_url,
                api_key=api_key,
                api_version=api_version,
            )

    api_key = _img_env("openai", "edit", "api_key", required=True)
    base_url = _img_env(
        "openai",
        "edit",
        "base_url",
        required=False,
        default="https://api.openai.com/v1",
    ).rstrip("/")
    try:
        return OpenAI(api_key=api_key, base_url=base_url)
    except TypeError:
        return OpenAI(api_key=api_key, base_url=base_url)


def _make_gemini_client(provider: str):
    try:
        from google import genai
    except Exception as exc:
        raise RuntimeError(
            _msg(
                "err.gemini_import",
                "Failed to import google-genai package: {err}",
                err=repr(exc),
            )
        )

    kwargs: dict[str, Any] = {}
    try:
        from ..providers import util_providers as providers  # type: ignore

        httpx_client = providers.make_httpx_client(verify=_ssl_verify_enabled())
        if httpx_client is not None:
            kwargs["http_options"] = {"httpx_client": httpx_client}
    except Exception:
        pass

    if provider == "vertexai":
        api_key = _img_env("vertexai", "edit", "api_key", required=False)
        from ..providers.util_providers import vertexai_tool_client_kwargs

        return genai.Client(**vertexai_tool_client_kwargs(api_key), **kwargs)

    api_key = _img_env("gemini", "edit", "api_key", required=True)
    return genai.Client(api_key=api_key, **kwargs)


def _get_model(provider: str) -> str:
    # 1. Try environment variables first
    p_up = provider.upper()
    v = _env_first(
        [
            f"UAGENT_{p_up}_IMG_EDIT_DEPNAME",
            f"UAGENT_{p_up}_IMG_GENERATE_DEPNAME",
        ],
        required=False,
        default="",
    )
    if v:
        return v

    # 2. Return provider-specific defaults
    default = default_image_model(provider)
    if default:
        return default

    # 3. Fallback to error
    raise RuntimeError(f"No default image model for provider: {provider}")


def _extract_image_items(
    resp: Any,
) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    b64_list: list[str] = []
    url_list: list[str] = []
    items: list[dict[str, Any]] = []
    data_list = getattr(resp, "data", None) or []
    for idx, item in enumerate(data_list, start=1):
        item_meta: dict[str, Any] = {"index": idx}
        b64 = getattr(item, "b64_json", None)
        if b64:
            b64_list.append(b64)
            item_meta["has_b64_json"] = True
        url = getattr(item, "url", None)
        if url:
            url_list.append(url)
            item_meta["url"] = url
        revised_prompt = getattr(item, "revised_prompt", None)
        if revised_prompt:
            item_meta["revised_prompt"] = revised_prompt
        items.append(item_meta)
    return b64_list, url_list, items


def _mime_type_for_image(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        return "image/jpeg"
    if suffix == ".webp":
        return "image/webp"
    return "image/png"


def _run_gemini_img2img(
    provider: str,
    image_model: str,
    src: Path,
    prompt: str,
    n: int,
) -> list[str]:
    try:
        from google.genai import types as gemini_types
    except Exception as exc:
        raise RuntimeError(
            _msg(
                "err.gemini_import",
                "Failed to import google-genai package: {err}",
                err=repr(exc),
            )
        )

    client = _make_gemini_client(provider)
    image_bytes = src.read_bytes()
    mime_type = _mime_type_for_image(src)

    contents = [
        gemini_types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
        prompt,
    ]

    b64_list: list[str] = []
    for _ in range(max(1, n)):
        try:
            config_cls = getattr(gemini_types, "GenerateContentConfig", None)
            if config_cls is not None:
                img_cfg_kw: dict[str, Any] = {"response_modalities": ["TEXT", "IMAGE"]}
                afc_cls = getattr(gemini_types, "AutomaticFunctionCallingConfig", None)
                if afc_cls is not None:
                    img_cfg_kw["automatic_function_calling"] = afc_cls(disable=True)
                resp = client.models.generate_content(
                    model=image_model,
                    contents=contents,
                    config=config_cls(**img_cfg_kw),
                )
            else:
                resp = client.models.generate_content(
                    model=image_model,
                    contents=contents,
                )
        except Exception:
            raise

        _record_response_usage(resp, field="usage_metadata")
        candidates = getattr(resp, "candidates", None) or []
        for candidate in candidates:
            content = getattr(candidate, "content", None)
            parts = getattr(content, "parts", None) or []
            for part in parts:
                inline = getattr(part, "inline_data", None) or getattr(
                    part, "inlineData", None
                )
                raw = getattr(inline, "data", None) if inline is not None else None
                if raw:
                    b64_list.append(base64.b64encode(bytes(raw)).decode("ascii"))

        if len(b64_list) >= n:
            break

    if not b64_list:
        raise RuntimeError("Gemini image edit returned no image data")
    return b64_list[:n]


def _run_meta_img2img(
    *, image_model: str, src: Path, prompt: str, n: int, size: str = ""
) -> list[str]:
    """Edit an image through Meta's one-shot Images API.

    Meta's documented one-off edit endpoint is ``/v1/images/edits``. The
    Responses API is suitable for conversational image refinement, but this
    tool receives a standalone local source image, so sending it as a
    multipart ``image`` upload avoids response-state semantics.
    """
    try:
        from openai import OpenAI
    except Exception as exc:
        raise RuntimeError(
            _msg(
                "err.openai_import",
                "Failed to import openai package: {err}",
                err=repr(exc),
            )
        )

    api_key = _env_first(["UAGENT_META_API_KEY", "META_API_KEY"])
    if not api_key:
        raise RuntimeError("Missing UAGENT_META_API_KEY (or META_API_KEY)")
    base_url = (env_get("UAGENT_META_BASE_URL") or "https://api.meta.ai/v1").rstrip("/")
    client = OpenAI(api_key=api_key, base_url=base_url)

    # Images generated by Meta can be refined via the Responses conversation;
    # the generated image itself need not be uploaded again.
    try:
        from .. import core as _core

        contexts = getattr(_core, "tool_context", {}) or {}
        state = contexts.get("generate_image", {}) if isinstance(contexts, dict) else {}
        # The Meta Responses ID is the authoritative continuation handle.
        # Do not require the local source path to match: the user may pass a
        # relative path, a copied artifact, or a renamed downloaded image.
        previous_response_id = (
            str(state.get("response_id") or "") if isinstance(state, dict) else ""
        )
    except Exception:
        previous_response_id = ""

    _meta_debug_log(
        "[img2img] Meta routing: "
        f"response_id={'present' if previous_response_id.startswith('resp_') else 'missing'}"
    )
    if previous_response_id.startswith("resp_"):
        try:
            response = client.responses.create(
                model=image_model,
                previous_response_id=previous_response_id,
                input=prompt,
                tools=[{"type": "image_generation"}],
            )
            _record_response_usage(response)
            output = getattr(response, "output", None) or []
            if isinstance(output, dict):
                output = [output]
            b64_list: list[str] = []
            for item in output:
                item_type = (
                    item.get("type", "")
                    if isinstance(item, dict)
                    else getattr(item, "type", "")
                )
                if item_type not in ("image_generation_call", "image_generation"):
                    continue
                result = (
                    (item.get("result") or item.get("b64_json"))
                    if isinstance(item, dict)
                    else (
                        getattr(item, "result", None) or getattr(item, "b64_json", None)
                    )
                )
                if result:
                    b64_list.append(str(result))
            if b64_list:
                new_id = str(getattr(response, "id", "") or "").strip()
                if new_id.startswith("resp_"):
                    try:
                        from .. import core as _core

                        setter = getattr(_core, "set_tool_context", None)
                        if callable(setter):
                            setter(
                                "generate_image",
                                {
                                    "response_id": new_id,
                                    "status": "completed",
                                    "image_path": str(src.resolve()),
                                },
                            )
                    except Exception:
                        pass
                _meta_debug_log(
                    "[img2img] Meta routing: response_id continuation succeeded"
                )
                return b64_list[: max(1, n)]
        except Exception as exc:
            _meta_debug_log(
                f"[img2img] Meta response refinement failed; falling back to image upload: {exc}",
                file=sys.stderr,
                flush=True,
            )

    edit_kwargs: dict[str, Any] = {
        "model": image_model,
        "prompt": prompt,
        "n": max(1, n),
        "response_format": "b64_json",
    }
    if size and size.lower() != "auto":
        edit_kwargs["size"] = size

    with src.open("rb") as image_fp:
        edit_kwargs["image"] = image_fp
        response = client.images.edit(**edit_kwargs)

    _record_response_usage(response)
    b64_list, _url_list, _items = _extract_image_items(response)
    if not b64_list:
        raise RuntimeError("Meta image edit returned no image data")
    return b64_list[:n]


def _record_response_usage(response: Any, *, field: str = "usage") -> None:
    try:
        from ..runtime.observability.image_generation import (
            record_active_tool_response_usage,
        )

        record_active_tool_response_usage(response, field=field)
    except Exception:
        # Diagnostics must never interfere with tool execution.
        pass


def _record_tool_error(exc: BaseException, *, provider: str, model: str) -> None:
    try:
        from ..runtime.llm_error_log import record_tool_error

        record_tool_error(provider=provider, model=model, error=exc)
    except Exception:
        # Diagnostics must never interfere with tool error handling.
        pass
    try:
        from ..runtime.observability.runtime import mark_active_tool_span_failed

        mark_active_tool_span_failed(type(exc).__name__)
    except Exception:
        pass


def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()

    image_path = str(args.get("img") or "").strip()
    prompt = str(args.get("prompt") or "").strip()
    mask_path = str(args.get("mask_path") or "").strip()
    if not image_path:
        return ToolExecutionText(
            _msg("err.image_path_empty", "[img2img] image_path is required"),
            status="invalid_args",
        )
    if not prompt:
        return ToolExecutionText(
            _msg("err.prompt_empty", "[img2img] prompt is empty"),
            status="invalid_args",
        )

    src = Path(image_path)
    if not src.exists() or not src.is_file():
        return _msg(
            "err.image_not_found",
            "[img2img] image file not found: {path}",
            path=image_path,
        )

    mask = Path(mask_path) if mask_path else None
    if mask is not None and (not mask.exists() or not mask.is_file()):
        return _msg(
            "err.mask_not_found",
            "[img2img] mask file not found: {path}",
            path=mask_path,
        )

    size = str(args.get("size") or "1024x1024")
    n = max(1, int(args.get("n") or 1))

    from uagent.utils.paths import get_image_generations_dir

    default_output_dir = str(get_image_generations_dir())
    output_dir = str(args.get("output_dir") or default_output_dir)
    file_prefix = str(args.get("prefix") or "img2img")
    provider = _provider()
    try:
        image_model = _get_model(provider)
    except RuntimeError:
        return _msg(
            "err.depname_missing",
            "[img2img] Image model (deployment name) is not set.\nPlease set UAGENT_<PROVIDER>_IMG_EDIT_DEPNAME or UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME.",
        )

    try:
        from uagent.llmcapa_util import (
            check_image_output_support,
            supports_responses_image_tool,
        )

        img_err = check_image_output_support(image_model, provider)
        if img_err:
            return ToolExecutionText(f"[img2img] {img_err}", status="failed")
        if (
            provider == "meta"
            and supports_responses_image_tool(image_model, provider) is False
        ):
            return ToolExecutionText(
                f"[img2img] Model '{image_model}' does not expose the "
                "required Meta Responses image capability.",
                status="failed",
            )
    except Exception:
        pass

    try:
        from uagent.llmcapa_util import check_image_size

        size_err = check_image_size(size, image_model, provider)
        if size_err:
            return ToolExecutionText(f"[img2img] {size_err}", status="failed")
    except Exception:
        pass

    stream = bool(args.get("stream", False))
    partial_raw = args.get("partial_images")
    partial_images = None
    if partial_raw not in (None, ""):
        try:
            partial_images = int(partial_raw)
        except (TypeError, ValueError):
            return ToolExecutionText(
                "[img2img] partial_images must be an integer", status="invalid_args"
            )
    if not stream:
        # Models may emit partial_images even for a non-streaming request.
        # It has no effect unless stream=true.
        partial_images = None
    try:
        from uagent.llmcapa_util import check_image_streaming

        stream_err = check_image_streaming(
            stream, partial_images, image_model, provider
        )
        if stream_err:
            return ToolExecutionText(f"[img2img] {stream_err}", status="failed")
    except Exception:
        pass

    try:
        outdir = os.path.abspath(_ensure_dir(output_dir))
    except Exception as e:
        return _msg(
            "err.mkdir_fail", "[img2img] Failed to create output_dir: {err}", err=e
        )

    quality = str(
        args.get("quality") or env_get("UAGENT_IMG_EDIT_QUALITY") or ""
    ).strip()
    background = str(
        args.get("background") or env_get("UAGENT_IMG_EDIT_BACKGROUND") or ""
    ).strip()
    output_format = _normalize_output_format(
        args.get("output_format") or env_get("UAGENT_IMG_EDIT_OUTPUT_FORMAT") or "png"
    )
    save_format = output_format if _is_gpt_image_model(image_model) else "png"
    compression_raw = args.get("output_compression")
    output_compression = None
    if compression_raw not in (None, ""):
        try:
            output_compression = int(compression_raw)
        except (TypeError, ValueError):
            return ToolExecutionText(
                "[img2img] output_compression must be an integer from 0 to 100",
                status="failed",
            )
        if not 0 <= output_compression <= 100:
            return ToolExecutionText(
                "[img2img] output_compression must be between 0 and 100",
                status="failed",
            )
        if output_format == "png":
            # PNG does not support this parameter. Ignore model-generated
            # values rather than failing a valid image request.
            output_compression = None
    try:
        from uagent.llmcapa_util import (
            check_image_capability_value,
            image_capability_max_outputs,
        )

        n = min(n, image_capability_max_outputs(image_model, provider, default=4))
        if image_model.strip().lower().startswith("gpt-image-") and quality in (
            "standard",
            "hd",
        ):
            quality = "auto"
        quality_err = check_image_capability_value(
            "quality_values", quality, image_model, provider
        )
        if quality_err:
            return ToolExecutionText(f"[img2img] {quality_err}", status="failed")
        format_err = check_image_capability_value(
            "output_formats", output_format, image_model, provider
        )
        if format_err:
            return ToolExecutionText(f"[img2img] {format_err}", status="failed")
        background_err = check_image_capability_value(
            "background_values", background, image_model, provider
        )
        if background_err:
            return ToolExecutionText(f"[img2img] {background_err}", status="failed")
        if background == "transparent" and output_format == "jpeg":
            return ToolExecutionText(
                "[img2img] transparent background requires png or webp",
                status="failed",
            )
    except Exception:
        n = min(n, 4)

    ts = time.strftime("%Y%m%d_%H%M%S")
    spinner = _StatusSpinner(cb, STATUS_LABEL)
    saved: list[str] = []
    partial_saved: list[str] = []
    url_list: list[str] = []
    warnings: list[str] = []
    api_mode = "legacy"

    if stream and provider in ("meta", "gemini", "vertexai"):
        warnings.append(
            "stream=true was ignored: this tool does not support streaming image "
            f"edits for provider={provider}. The edit ran without streaming."
        )

    try:
        spinner.start()

        if provider == "meta":
            api_mode = "responses"
            if mask is not None:
                return _msg(
                    "err.mask_unsupported",
                    "[img2img] mask_path is not supported for Meta Model API.",
                )
            b64_list = _run_meta_img2img(
                image_model=image_model,
                src=src,
                prompt=prompt,
                n=n,
                size=size,
            )
            saved.extend(_save_many(outdir, file_prefix, ts, b64_list, save_format))
        elif provider in ("gemini", "vertexai"):
            api_mode = "gemini"
            if mask is not None:
                return _msg(
                    "err.mask_unsupported",
                    "[img2img] mask_path is not supported for Gemini/Vertex AI in this tool.",
                )
            b64_list = _run_gemini_img2img(provider, image_model, src, prompt, n)
            saved.extend(_save_many(outdir, file_prefix, ts, b64_list, save_format))
        else:
            api_mode = "images"
            client = _make_client(provider)
            gen_kwargs: dict[str, Any] = {
                "model": image_model,
                "prompt": prompt,
                "size": size,
                "n": n,
            }

            if _is_gpt_image_model(image_model):
                gen_kwargs["output_format"] = output_format
                if output_compression is not None:
                    gen_kwargs["output_compression"] = output_compression
                # GPT image models accept: auto, low, medium, high
                # Reject DALL-E-only values (standard, hd) to avoid API error
                if quality:
                    if quality in ("standard", "hd"):
                        quality = "auto"
                    gen_kwargs["quality"] = quality
                bg = background or "auto"
                if bg != "auto":
                    # Only valid values: "transparent", "opaque". Map "white"/other to "opaque"
                    if bg not in ("transparent", "opaque"):
                        bg = "opaque"
                    gen_kwargs["background"] = bg
            else:
                gen_kwargs["response_format"] = "b64_json"
            if stream:
                gen_kwargs["stream"] = True
                if partial_images is not None:
                    gen_kwargs["partial_images"] = partial_images

            with src.open("rb") as image_fp:
                gen_kwargs["image"] = image_fp
                if mask is not None:
                    with mask.open("rb") as mask_fp:
                        gen_kwargs["mask"] = mask_fp
                        resp = client.images.edit(**gen_kwargs)
                else:
                    resp = client.images.edit(**gen_kwargs)

            if stream:
                streamed = read_image_stream(
                    resp,
                    event_prefix="image_edit",
                    mime=_image_mime(save_format),
                    image_event=getattr(cb, "image_event", None),
                )
                _record_response_usage(streamed)
                b64_list = streamed["b64_list"]
                if streamed["partial_b64_list"]:
                    partial_saved.extend(
                        _save_many(
                            _ensure_dir(os.path.join(outdir, "partials")),
                            f"{file_prefix}_partial",
                            ts,
                            streamed["partial_b64_list"],
                            save_format,
                        )
                    )
            else:
                _record_response_usage(resp)
                b64_list, url_list, _items = _extract_image_items(resp)
            if b64_list:
                saved.extend(_save_many(outdir, file_prefix, ts, b64_list, save_format))
            if url_list:
                for i, url in enumerate(url_list):
                    fn = (
                        f"{file_prefix}_{ts}_url_{i + 1}.{_image_extension(save_format)}"
                        if len(url_list) > 1
                        else f"{file_prefix}_{ts}_url.{_image_extension(save_format)}"
                    )
                    out_path = os.path.join(outdir, fn)
                    _download_to_png(url, out_path)
                    saved.append(out_path)
    except Exception as e:
        _record_tool_error(e, provider=provider, model=image_model)
        return _msg(
            "err.gen_fail",
            "[img2img] Image edit failed.\nprovider={provider} model={model} size={size} n={n}\n{err}",
            provider=provider,
            model=image_model,
            size=size,
            n=n,
            err=repr(e),
        )
    finally:
        try:
            spinner.stop()
        except Exception:
            pass

    if not saved:
        return _msg("err.no_saved", "[img2img] Image data was empty")

    include_base64 = bool(args.get("include_base64", False))
    attachments = []
    for path in saved:
        attachment: dict[str, Any] = {
            "type": "image",
            "mime": _image_mime(save_format),
            "name": os.path.basename(path),
            "path": path,
        }
        if include_base64:
            with open(path, "rb") as image_file:
                attachment["data_base64"] = base64.b64encode(image_file.read()).decode(
                    "ascii"
                )
        attachments.append(attachment)

    print(
        f"[img2img] saved provider={provider} model={image_model} api={api_mode} files={saved!r}",
        file=sys.stderr,
        flush=True,
    )

    try:
        from ..runtime.artifact_helpers import register_artifacts

        artifacts = register_artifacts(
            saved,
            metadata={"provider": provider, "model": image_model, "prompt": prompt},
        )
        partial_artifacts = (
            register_artifacts(
                partial_saved,
                metadata={
                    "provider": provider,
                    "model": image_model,
                    "prompt": prompt,
                    "partial": True,
                },
            )
            if partial_saved
            else []
        )
    except Exception:
        artifacts = []
        partial_artifacts = []

    data: dict[str, Any] = {
        "provider": provider,
        "api_mode": api_mode,
        "artifacts": artifacts,
        "model": image_model,
        "img": str(src),
        "mask_path": str(mask) if mask is not None else None,
        "prompt": prompt,
        "size": size,
        "n": n,
        "output_dir": outdir,
        "saved_files": saved,
        "attachments": attachments,
    }
    if stream:
        data["partial_files"] = partial_saved
        data["partial_artifacts"] = partial_artifacts
    if warnings:
        data["warnings"] = warnings

    return make_std_response(True, _msg("ok.generated", "[OK] generated"), data)


def run_tool(args: dict[str, Any]) -> str:
    """Tool boundary: convert the implementation's returns to the envelope.

    _run_tool_impl returns plain error texts, ToolExecutionText with an
    explicit status, or (on success) a standard envelope. Plain texts
    are failures; ToolExecutionText keeps its explicit status.
    """
    result = _run_tool_impl(args)
    try:
        parsed = json.loads(result)
    except Exception:
        parsed = None
    if isinstance(parsed, dict) and "ok" in parsed and "msg" in parsed:
        return result
    status = getattr(result, "_uag_execution_status", None)
    if status == "invalid_args":
        return make_std_response(False, str(result), status="invalid_args")
    if status == "success":
        return make_std_response(True, str(result))
    return make_std_response(False, str(result))
