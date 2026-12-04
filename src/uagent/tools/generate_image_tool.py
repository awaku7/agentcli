# tools/generate_image_tool.py
# -*- coding: utf-8 -*-
"""generate_image tool

Purpose:
- Generate an image from a text prompt, save it as a PNG file, and return the path.
- Opening is handled by the caller (CLI/GUI/Web).

Supported:
- provider: UAGENT_IMG_GENERATE_PROVIDER (fallback: UAGENT_PROVIDER)
- model/deployment: UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME

Note:
- Image generation APIs depend on provider/SDK support, subscription, and region.
  In case of error, check differences in model/permissions/response format.
"""

from __future__ import annotations

import base64
import io
import json
import os
import ssl
import sys
import time
import traceback
from typing import Any

from ..env_utils import env_get
from ..image_defaults import default_image_model
from ..runtime.observability.image_generation import (
    observe_image_generation,
    record_image_request,
    record_image_usage,
    record_image_response_usage,
    record_image_success,
)
from ..runtime.tool_execution_result import ToolExecutionText
from ..image_output import (
    image_extension as _image_extension,
    image_mime as _image_mime,
    normalize_output_format as _normalize_output_format,
)
from .openers import open_image_with_default_app
from .context import get_callbacks
from .i18n_helper import make_tool_translator
from .response_util import make_std_response

_ = make_tool_translator(__file__)


def _msg(key: str, default: str, **kwargs: Any) -> str:
    return _(key, default=default).format(**kwargs)


BUSY_LABEL = True
STATUS_LABEL = "tool:generate_image"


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


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "tool_level": 1,
    # "std": every run_tool return is a standard-envelope JSON object
    # ({"ok": bool, "st": outcome code, "msg": summary, "d": payload}).
    "std": 1,
    "x_parallel_safe": True,
    "function": {
        "name": "generate_image",
        "description": _(
            "tool.description",
            default="Generates an image from a text prompt, saves it as a PNG, and returns the file path. Opening is handled by the caller (CLI/GUI/Web).",
        ),
        "x_search_terms": _(
            "x_search_terms",
            default=[
                "generate_image",
                "generate image",
                "image generation",
                "png",
                "text to image",
                "art",
            ],
        ),
        "x_search_terms_en": [
            "generate_image",
            "generate image",
            "image generation",
            "png",
            "text to image",
            "art",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": _(
                        "param.prompt.description",
                        default="Instructions (prompt) for the image you want to generate.",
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
                        default="Directory to save images (relative or absolute). Defaults to outputs/image_generations if omitted.",
                    ),
                },
                "include_base64": {
                    "type": "boolean",
                    "description": _(
                        "param.include_base64.description",
                        default="Include base64 image data for remote clients.",
                    ),
                    # Keep large image bytes out of the LLM tool loop by default.
                    # Remote callers can opt in explicitly with true.
                    "default": False,
                },
                "prefix": {
                    "type": "string",
                    "description": _(
                        "param.prefix.description",
                        default="Prefix for the saved filename (optional).",
                    ),
                    "default": "img",
                },
                "moderation": {
                    "type": "string",
                    "description": _(
                        "param.moderation.description",
                        default="Image moderation mode (optional).",
                    ),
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
            "required": ["prompt"],
        },
    },
}


def _get_provider() -> str:
    """Select provider for image generation."""
    p = (
        (
            env_get("UAGENT_IMG_GENERATE_PROVIDER")
            or env_get("UAGENT_PROVIDER")
            or "azure"
        )
        .strip()
        .lower()
    )
    if p not in (
        "azure",
        "openai",
        "bedrock",
        "openrouter",
        "gemini",
        "nvidia",
        "vertexai",
        "zai",
        "grok",
        "meta",
    ):
        raise RuntimeError(
            _msg(
                "err.invalid_provider",
                "invalid provider for image generation: {provider!r} (UAGENT_IMG_GENERATE_PROVIDER/UAGENT_PROVIDER)",
                provider=p,
            )
        )
    return p


def _env_first(keys: list[str], *, required: bool, default: str = "") -> str:
    for k in keys:
        v = (env_get(k) or "").strip()
        if v:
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
    """Resolve image env vars."""
    p = provider.strip().upper()
    m = mode.strip().upper()
    n = name.strip().upper()
    keys = [f"UAGENT_{p}_IMG_{m}_{n}", f"UAGENT_{p}_{n}"]
    return _env_first(keys, required=required, default=default)


def _ssl_verify_enabled() -> bool:
    """Default: no verification. Enable only if UAGENT_SSL_VERIFY=1/true/yes/on."""
    v = (env_get("UAGENT_SSL_VERIFY") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def _env_bool(name: str, default: bool = False) -> bool:
    v = (env_get(name) or "").strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


def _urlopen_kwargs() -> dict[str, Any]:
    """Generate extra args for urllib. Return unverified context if verification is disabled."""
    if _ssl_verify_enabled():
        return {}
    ctx = ssl._create_unverified_context()
    return {"context": ctx}


def _get_image_depname(cb_get_env, provider: str) -> str:
    """Resolve image-generation model/deployment name.

    Do not fall back to UAGENT_<PROVIDER>_DEPNAME here: that variable is often
    used for chat models, and passing a chat model to the image endpoint causes
    errors such as "The model 'gpt-5.5' does not exist.".
    """
    p = provider.strip().upper()
    key = f"UAGENT_{p}_IMG_GENERATE_DEPNAME"
    v = (env_get(key) or "").strip()
    if v:
        return v
    default = default_image_model(provider)
    if default:
        return default
    raise RuntimeError(
        _msg(
            "err.required_env_vars_missing",
            "required env var is missing (tried: {keys})",
            keys=key,
        )
    )


def _ensure_dir(p: str) -> str:
    p2 = os.path.expanduser(p)
    os.makedirs(p2, exist_ok=True)
    return p2


def _write_png_bytes(raw: bytes, out_path: str) -> None:
    # Preserve the requested encoded format. Legacy PNG callers still get a
    # real PNG when a provider returns WebP bytes (notably Meta Muse).
    output = raw
    if str(out_path).lower().endswith(".png"):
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
            # Preserve the old behavior for formats Pillow cannot decode.
            pass
    with open(out_path, "wb") as f:
        f.write(output)


def _write_png_from_b64(b64_data: str, out_path: str) -> None:
    # Accept raw base64 and data URIs returned by compatible gateways.
    value = str(b64_data or "").strip()
    if value.startswith("data:") and "," in value:
        value = value.split(",", 1)[1]
    raw = base64.b64decode(value, validate=False)
    _write_png_bytes(raw, out_path)


def _sanitize_size_for_provider(size: str) -> str:
    return size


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
        _write_png_from_b64(b64, out_path)
        saved.append(out_path)
    return saved


def _download_to_png(url: str, out_path: str) -> None:
    from urllib.request import Request, urlopen

    req = Request(url, headers={"User-Agent": "generate_image_tool"})
    with urlopen(req, **_urlopen_kwargs()) as resp:
        raw = resp.read()
    _write_png_bytes(raw, out_path)


def _meta_debug_log(*args: Any, **kwargs: Any) -> None:
    """Emit Meta image diagnostics only when explicitly enabled."""
    if _env_bool("UAGENT_IMG_GENERATE_DEBUG", False):
        print(*args, **kwargs)


def _image_debug_log(provider: str, *args: Any, **kwargs: Any) -> None:
    """Emit image diagnostics, gating Meta output behind the debug opt-in."""
    if provider == "meta":
        _meta_debug_log(*args, **kwargs)
    else:
        print(*args, **kwargs)


def _run_meta_images(*, image_model: str, prompt: str, n: int) -> dict[str, Any]:
    """Generate images through Meta's Responses API image-generation tool."""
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
    api_key = _env_first(["UAGENT_META_API_KEY", "META_API_KEY"], required=True)
    base_url = _env_first(
        ["UAGENT_META_BASE_URL"], required=False, default="https://api.meta.ai/v1"
    ).rstrip("/")
    client = OpenAI(api_key=api_key, base_url=base_url)
    b64_list: list[str] = []
    items: list[dict[str, Any]] = []
    response_ids: list[str] = []
    _meta_debug_log(
        f"[generate_image] Meta request model={image_model} base_url={base_url} n={n}",
        file=sys.stderr,
        flush=True,
    )
    for idx in range(max(1, n)):
        response = client.responses.create(
            model=image_model,
            input=prompt,
        )
        record_image_response_usage(response)
        response_id = str(getattr(response, "id", "") or "").strip()
        if response_id.startswith("resp_"):
            response_ids.append(response_id)
        output = getattr(response, "output", None) or []
        if isinstance(output, dict):
            output = [output]
        _meta_debug_log(
            "[generate_image] Meta response "
            f"type={type(response).__name__} "
            f"id={getattr(response, 'id', None)!r} "
            f"status={getattr(response, 'status', None)!r} "
            f"output_count={len(output) if isinstance(output, (list, tuple)) else 'n/a'}",
            file=sys.stderr,
            flush=True,
        )
        found = None
        for item in output:
            if isinstance(item, dict):
                item_type = str(item.get("type", "") or "")
                item_result = item.get("result") or item.get("b64_json")
            else:
                item_type = str(getattr(item, "type", "") or "")
                item_result = getattr(item, "result", None) or getattr(
                    item, "b64_json", None
                )
            _meta_debug_log(
                f"[generate_image] Meta output type={item_type!r} "
                f"result_present={bool(item_result)} "
                f"result_length={len(item_result) if isinstance(item_result, str) else 0}",
                file=sys.stderr,
                flush=True,
            )
            if item_type not in ("image_generation_call", "image_generation"):
                continue
            found = item_result
            if found:
                break
        if not found:
            # Be tolerant of SDK versions returning plain dictionaries.
            payload = response.model_dump() if hasattr(response, "model_dump") else {}
            if not payload and isinstance(response, dict):
                payload = response
            for item in payload.get("output", []) if isinstance(payload, dict) else []:
                if isinstance(item, dict) and item.get("type") in (
                    "image_generation_call",
                    "image_generation",
                ):
                    found = item.get("result") or item.get("b64_json")
                    if found:
                        break
        if not found:
            raise RuntimeError("Meta Responses API returned no image data")
        _meta_debug_log(
            f"[generate_image] Meta image data found index={idx + 1} "
            f"length={len(found) if isinstance(found, str) else 0}",
            file=sys.stderr,
            flush=True,
        )
        b64_list.append(str(found))
        items.append({"index": idx + 1, "has_b64_json": True})
    return {
        "b64_list": b64_list,
        "url_list": [],
        "items": items,
        "response_id": response_ids[-1] if response_ids else "",
    }


def _remember_meta_image_response(response_id: str, image_path: str = "") -> None:
    """Keep the latest Meta image response separate from chat continuation."""
    if not response_id.startswith("resp_"):
        return
    try:
        from .. import core as _core

        setter = getattr(_core, "set_tool_context", None)
        if callable(setter):
            context = {"response_id": response_id, "status": "completed"}
            if image_path:
                context["image_path"] = os.path.abspath(image_path)
            setter("generate_image", context)
    except Exception:
        pass


def _run_responses_images(
    *,
    image_model: str,
    mainline_model: str,
    prompt: str,
    size: str,
    n: int,
    quality: str = "",
    background: str = "",
    output_format: str = "png",
    output_compression: int | None = None,
) -> dict[str, Any]:
    """Generate images through the OpenAI Responses image-generation tool."""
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
    api_key = _img_env("openai", "generate", "api_key", required=True)
    base_url = _img_env(
        "openai",
        "generate",
        "base_url",
        required=False,
        default="https://api.openai.com/v1",
    ).rstrip("/")
    client = OpenAI(api_key=api_key, base_url=base_url)
    tool: dict[str, Any] = {"type": "image_generation", "model": image_model}
    for key, value in (
        ("size", size),
        ("quality", quality),
        ("background", background),
        ("output_format", output_format),
        ("output_compression", output_compression),
    ):
        if value not in (None, ""):
            tool[key] = value
    b64_list: list[str] = []
    items: list[dict[str, Any]] = []
    # The Responses image_generation tool does not accept tools[0].n.
    # Request multiple outputs as separate Responses calls instead.
    for _ in range(max(1, n)):
        response = client.responses.create(
            model=mainline_model,
            input=prompt,
            tools=[tool],
        )
        record_image_response_usage(response)
        output = getattr(response, "output", None) or []
        if isinstance(output, dict):
            output = [output]
        if not output and isinstance(response, dict):
            output = response.get("output") or []
            if isinstance(output, dict):
                output = [output]
        for item in output:
            item_type = (
                item.get("type", "")
                if isinstance(item, dict)
                else getattr(item, "type", "")
            )
            if item_type not in ("image_generation_call", "image_generation"):
                continue
            if isinstance(item, dict):
                result = item.get("result") or item.get("b64_json")
            else:
                result = getattr(item, "result", None) or getattr(
                    item, "b64_json", None
                )
            if result:
                b64_list.append(str(result))
                items.append({"index": len(b64_list), "responses_image_tool": True})
    if not b64_list:
        raise RuntimeError("Responses API returned no image data")
    return {"b64_list": b64_list, "url_list": [], "items": items}


def _run_openai_images(
    provider: str,
    image_model: str,
    prompt: str,
    size: str,
    n: int,
    *,
    moderation: str = "",
    quality: str = "",
    background: str = "",
    output_format: str = "png",
    output_compression: int | None = None,
    stream: bool = False,
    partial_images: int | None = None,
) -> dict[str, Any]:
    try:
        from openai import AzureOpenAI, OpenAI
    except Exception as e:
        raise RuntimeError(
            _msg(
                "err.openai_import",
                "Failed to import openai package: {err}",
                err=repr(e),
            )
        )

    http_client = None
    try:
        from ..providers import util_providers as providers  # type: ignore

        http_client = providers.make_httpx_client(verify=_ssl_verify_enabled())
        if http_client is None:
            raise RuntimeError(
                _("err.httpx_unavailable", default="httpx is not available")
            )
    except Exception as e:
        raise RuntimeError(
            _msg("err.httpx_init", "Failed to initialize httpx: {err}", err=repr(e))
        )

    if provider == "azure":
        base_url = _img_env("azure", "generate", "base_url", required=True).rstrip("/")
        api_key = _img_env("azure", "generate", "api_key", required=True)
        api_version = _img_env("azure", "generate", "api_version", required=True)

        try:
            client = AzureOpenAI(
                azure_endpoint=base_url,
                api_key=api_key,
                api_version=api_version,
                http_client=http_client,
            )
        except TypeError:
            client = AzureOpenAI(
                azure_endpoint=base_url,
                api_key=api_key,
                api_version=api_version,
            )
    else:
        if provider == "nvidia":
            api_key = _img_env("nvidia", "generate", "api_key", required=True)
            base_url = _img_env(
                "nvidia",
                "generate",
                "base_url",
                required=False,
                default="https://integrate.api.nvidia.com/v1",
            ).rstrip("/")
        elif provider == "bedrock":
            api_key = _img_env("bedrock", "generate", "api_key", required=True)
            base_url = _img_env(
                "bedrock", "generate", "base_url", required=True
            ).rstrip("/")
        elif provider == "openrouter":
            api_key = _img_env("openrouter", "generate", "api_key", required=True)
            base_url = _img_env(
                "openrouter",
                "generate",
                "base_url",
                required=False,
                default="https://openrouter.ai/api/v1",
            ).rstrip("/")
        else:
            api_key = _img_env("openai", "generate", "api_key", required=True)
            base_url = _img_env(
                "openai",
                "generate",
                "base_url",
                required=False,
                default="https://api.openai.com/v1",
            ).rstrip("/")

        try:
            client = OpenAI(api_key=api_key, base_url=base_url, http_client=http_client)
        except TypeError:
            client = OpenAI(api_key=api_key, base_url=base_url)

    gen_kwargs: dict[str, Any] = {
        "model": image_model,
        "prompt": prompt,
        "size": size,
        "n": n,
    }
    if moderation:
        gen_kwargs["moderation"] = moderation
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

    try:
        resp = client.images.generate(**gen_kwargs)
    except Exception as e:
        # Some OpenAI-compatible image endpoints/models no longer accept
        # response_format. Retry without it and rely on the default response,
        # which may contain either b64_json or url (both are handled below).
        err_text = repr(e)
        if (
            "response_format" in gen_kwargs
            and "Unknown parameter" in err_text
            and "response_format" in err_text
        ):
            gen_kwargs.pop("response_format", None)
            resp = client.images.generate(**gen_kwargs)
        else:
            raise
    b64_list: list[str] = []
    url_list: list[str] = []
    items: list[dict[str, Any]] = []

    if stream:
        partial_b64_list: list[str] = []
        stream_usage = None
        for event in resp:
            payload = event if isinstance(event, dict) else {}
            if not payload and hasattr(event, "model_dump"):
                payload = event.model_dump()
            if isinstance(payload, dict) and payload.get("usage") is not None:
                stream_usage = payload["usage"]
            candidate = payload.get("b64_json") if isinstance(payload, dict) else None
            if not candidate and isinstance(payload, dict):
                data = payload.get("data")
                if isinstance(data, dict):
                    candidate = data.get("b64_json")
                elif isinstance(data, list):
                    candidate = next(
                        (
                            item.get("b64_json")
                            for item in data
                            if isinstance(item, dict)
                        ),
                        None,
                    )
            if candidate:
                event_type = (
                    str(payload.get("type", "")).lower()
                    if isinstance(payload, dict)
                    else ""
                )
                target = partial_b64_list if "partial" in event_type else b64_list
                is_partial = "partial" in event_type
                target.append(str(candidate))
                items.append(
                    {
                        "index": len(target),
                        "stream": True,
                        "partial": is_partial,
                    }
                )
                image_event = getattr(get_callbacks(), "image_event", None)
                if image_event is not None:
                    try:
                        image_event(
                            {
                                "event": (
                                    "image_generation.partial_image"
                                    if is_partial
                                    else "image_generation.completed"
                                ),
                                "index": len(target),
                                "mime": _image_mime(output_format),
                                "data_base64": str(candidate),
                                "is_final": not is_partial,
                            }
                        )
                    except Exception:
                        pass
        record_image_usage(stream_usage)
        return {
            "b64_list": b64_list,
            "partial_b64_list": partial_b64_list,
            "url_list": [],
            "items": items,
        }

    record_image_response_usage(resp)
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

    if not b64_list and not url_list:
        raise RuntimeError(
            _(
                "err.empty_data",
                default="Image data was empty (resp.data is empty or b64_json/url is missing)",
            )
        )

    return {"b64_list": b64_list, "url_list": url_list, "items": items}


def _run_gemini_images(
    provider: str,
    image_model: str,
    prompt: str,
    size: str,
    n: int,
) -> list[str]:
    try:
        from google import genai
        from google.genai import types as gemini_types
    except Exception as e:
        raise RuntimeError(
            _msg(
                "err.gemini_import",
                "Failed to import google-genai package: {err}",
                err=repr(e),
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

    try:
        if provider == "vertexai":
            api_key = _img_env("vertexai", "generate", "api_key", required=False)
            client = genai.Client(
                vertexai=True,
                api_key=api_key,
                **kwargs,
            )
        else:
            api_key = _img_env("gemini", "generate", "api_key", required=True)
            client = genai.Client(api_key=api_key, **kwargs)
    except Exception as e:
        raise RuntimeError(f"Failed to initialize Gemini/VertexAI client: {e}")

    image_config_kwargs: dict[str, Any] = {}

    try:
        print(
            f"[generate_image] provider={provider} image_model={image_model} size={size} n={n}",
            file=sys.stderr,
        )
        if "imagen" in image_model.lower():
            # Imagen 4 specific config (google-genai SDK 1.x uses generate_images/GenerateImagesConfig)
            image_config_kwargs = {"number_of_images": n}
            if size == "1024x1024":
                image_config_kwargs["aspect_ratio"] = "1:1"
            elif size == "1024x1536":
                image_config_kwargs["aspect_ratio"] = "2:3"
            elif size == "1536x1024":
                image_config_kwargs["aspect_ratio"] = "3:2"

            # Check for GenerateImagesConfig (google-genai v1+)
            try:
                config_cls = getattr(gemini_types, "GenerateImagesConfig")
                method = client.models.generate_images
            except AttributeError:
                # Fallback to older or different SDK version naming if necessary
                config_cls = getattr(gemini_types, "GenerateImageConfig", None)
                method = getattr(client.models, "generate_image", None)

            if method is None or config_cls is None:
                raise RuntimeError(
                    "Could not find generate_images/generate_image method in SDK."
                )

            resp = method(
                model=image_model,
                prompt=prompt,
                config=config_cls(**image_config_kwargs),
            )
            b64_list: list[str] = []
            generated_images = getattr(resp, "generated_images", None) or []
            if not generated_images and hasattr(resp, "images"):
                generated_images = resp.images

            for img in generated_images:
                # Structure: GeneratedImage.image.image_bytes
                img_obj = getattr(img, "image", img)
                raw = getattr(img_obj, "image_bytes", None)
                if raw:
                    b64_list.append(base64.b64encode(bytes(raw)).decode("ascii"))
        else:
            # Traditional Gemini multimodal generation
            gen_cfg_kw: dict[str, Any] = {
                "response_modalities": ["TEXT", "IMAGE"],
                "image_config": gemini_types.ImageConfig(**image_config_kwargs),
            }
            try:
                afc_cls = getattr(gemini_types, "AutomaticFunctionCallingConfig", None)
                if afc_cls is not None:
                    gen_cfg_kw["automatic_function_calling"] = afc_cls(disable=True)
            except Exception:
                pass
            resp = client.models.generate_content(
                model=image_model,
                contents=prompt,
                config=gemini_types.GenerateContentConfig(**gen_cfg_kw),
            )
            b64_list = []
            candidates = getattr(resp, "candidates", None) or []
            print(
                f"[generate_image] Gemini resp_type={type(resp).__name__} candidates={len(candidates)}",
                file=sys.stderr,
            )
            for candidate in candidates:
                content = getattr(candidate, "content", None)
                parts = getattr(content, "parts", None) or []
                print(
                    f"[generate_image] candidate parts={len(parts)}",
                    file=sys.stderr,
                )
                for part in parts:
                    inline = getattr(part, "inline_data", None) or getattr(
                        part, "inlineData", None
                    )
                    raw = getattr(inline, "data", None) if inline is not None else None
                    if raw:
                        print("[generate_image] found inline_data", file=sys.stderr)
                        b64_list.append(base64.b64encode(bytes(raw)).decode("ascii"))
    except Exception:
        traceback.print_exc(file=sys.stderr)
        raise
    record_image_response_usage(resp, field="usage_metadata")
    if not b64_list:
        raise RuntimeError(
            _msg(
                "err.empty_data",
                "Image data was empty (candidates/inline_data is empty or missing)",
            )
        )
    return b64_list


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


@observe_image_generation
def _run_tool_impl(args: dict[str, Any]) -> str:
    cb = get_callbacks()

    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return ToolExecutionText(
            _(
                "err.prompt_empty",
                default="[generate_image] prompt is empty",
            ),
            status="invalid_args",
        )

    size = str(args.get("size") or "1024x1024")
    n = max(1, int(args.get("n") or 1))

    from uagent.utils.paths import get_image_generations_dir

    default_output_dir = str(get_image_generations_dir())
    output_dir = str(args.get("output_dir") or default_output_dir)
    file_prefix = str(args.get("prefix") or "img")
    provider = _get_provider()
    try:
        image_model = _get_image_depname(cb.get_env, provider)
        if provider in ("gemini", "vertexai") and not image_model:
            image_model = default_image_model(provider) or "gemini-nano-banana-2.1"
        try:
            from uagent.llmcapa_util import (
                check_image_output_support,
                supports_responses_image_tool,
            )

            img_err = check_image_output_support(image_model, provider)
            if img_err:
                return ToolExecutionText(f"[generate_image] {img_err}", status="failed")
            if (
                provider == "meta"
                and supports_responses_image_tool(image_model, provider) is False
            ):
                return ToolExecutionText(
                    f"[generate_image] Model '{image_model}' does not expose the "
                    "required Meta Responses image capability.",
                    status="failed",
                )
        except Exception:
            pass
    except RuntimeError:
        if provider in ("gemini", "vertexai"):
            image_model = default_image_model(provider) or "gemini-nano-banana-2.1"
        else:
            return _(
                "err.depname_missing",
                default=(
                    "[generate_image] Image model (deployment name) is not set.\n"
                    "Please set the environment variable UAGENT_<PROVIDER>_IMG_GENERATE_DEPNAME."
                ),
            )

    try:
        from uagent.llmcapa_util import check_image_size

        size_err = check_image_size(size, image_model, provider)
        if size_err:
            return ToolExecutionText(f"[generate_image] {size_err}", status="failed")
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
                "[generate_image] partial_images must be an integer",
                status="invalid_args",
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
            return ToolExecutionText(f"[generate_image] {stream_err}", status="failed")
    except Exception:
        pass

    try:
        outdir = os.path.abspath(_ensure_dir(output_dir))
    except Exception as e:
        return _msg(
            "err.mkdir_fail",
            "[generate_image] Failed to create output_dir: {err}",
            err=e,
        )

    ts = time.strftime("%Y%m%d_%H%M%S")
    saved: list[str] = []
    partial_saved: list[str] = []
    url_list: list[str] = []
    api_mode = "legacy"
    spinner = _StatusSpinner(cb, STATUS_LABEL)
    debug = _env_bool("UAGENT_IMG_GENERATE_DEBUG", False)
    save_meta = debug or _env_bool("UAGENT_IMG_GENERATE_SAVE_META", False)
    moderation_raw = str(
        args.get("moderation") or env_get("UAGENT_IMG_GENERATE_MODERATION") or ""
    ).strip()
    moderation = moderation_raw.lower()
    if moderation in ("safe", "standard", "default"):
        moderation = "auto"
    quality = str(
        args.get("quality") or env_get("UAGENT_IMG_GENERATE_QUALITY") or ""
    ).strip()
    background = str(
        args.get("background") or env_get("UAGENT_IMG_GENERATE_BACKGROUND") or ""
    ).strip()
    output_format = _normalize_output_format(
        args.get("output_format")
        or env_get("UAGENT_IMG_GENERATE_OUTPUT_FORMAT")
        or "png"
    )
    save_format = output_format if _is_gpt_image_model(image_model) else "png"
    compression_raw = args.get("output_compression")
    output_compression = None
    if compression_raw not in (None, ""):
        try:
            output_compression = int(compression_raw)
        except (TypeError, ValueError):
            return ToolExecutionText(
                "[generate_image] output_compression must be an integer from 0 to 100",
                status="failed",
            )
        if not 0 <= output_compression <= 100:
            return ToolExecutionText(
                "[generate_image] output_compression must be between 0 and 100",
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
        # DALL-E-only quality values were historically mapped to auto for GPT
        # Image models; preserve that compatibility before validating enums.
        if image_model.strip().lower().startswith("gpt-image-") and quality in (
            "standard",
            "hd",
        ):
            quality = "auto"
        quality_err = check_image_capability_value(
            "quality_values", quality, image_model, provider
        )
        if quality_err:
            return ToolExecutionText(f"[generate_image] {quality_err}", status="failed")
        format_err = check_image_capability_value(
            "output_formats", output_format, image_model, provider
        )
        if format_err:
            return ToolExecutionText(f"[generate_image] {format_err}", status="failed")
        background_err = check_image_capability_value(
            "background_values", background, image_model, provider
        )
        if background_err:
            return ToolExecutionText(
                f"[generate_image] {background_err}", status="failed"
            )
        if background == "transparent" and output_format == "jpeg":
            return ToolExecutionText(
                "[generate_image] transparent background requires png or webp",
                status="failed",
            )
    except Exception:
        # Capability metadata is advisory; unknown/older llmcapa versions keep
        # the previous permissive behavior.
        n = min(n, 4)
    meta_payload: dict[str, Any] = {
        "provider": provider,
        "model": image_model,
        "prompt": prompt,
        "size": size,
        "n": n,
        "timestamp": ts,
        "debug": debug,
        "save_meta": save_meta,
        "moderation": moderation or None,
        "quality": quality or None,
        "background": background or None,
        "output_format": output_format,
        "output_compression": output_compression,
        "api_mode": api_mode,
    }
    try:
        if debug:
            spinner.start()
        size2 = _sanitize_size_for_provider(size)
        meta_payload["size"] = size2
        record_image_request(
            provider=provider,
            model=image_model,
            size=size2,
            n=n,
            quality=quality,
            output_format=save_format,
        )
        if provider == "meta":
            res = _run_meta_images(image_model=image_model, prompt=prompt, n=n)
            b64_list = res.get("b64_list") or []
            meta_payload["items"] = res.get("items") or []
            meta_response_id = str(res.get("response_id") or "")
            if meta_response_id:
                _remember_meta_image_response(meta_response_id)
                meta_payload["response_id"] = meta_response_id
            if b64_list:
                saved.extend(_save_many(outdir, file_prefix, ts, b64_list, save_format))
            if meta_response_id and saved:
                _remember_meta_image_response(meta_response_id, saved[-1])
        elif provider in ("openai", "azure", "bedrock", "openrouter", "nvidia"):
            try:
                from uagent.llmcapa_util import (
                    responses_image_mainline_required,
                    supports_responses_api,
                    supports_responses_image_tool,
                )

                mainline_model = (
                    env_get("UAGENT_OPENAI_DEPNAME") or env_get("UAGENT_DEPNAME") or ""
                ).strip()
                mainline_supported = (
                    responses_image_mainline_required(image_model, provider) is not True
                    or supports_responses_api(mainline_model, provider) is True
                )
                responses_image_tool = (
                    provider == "openai"
                    and bool(mainline_model)
                    and mainline_supported
                    and not stream
                    and supports_responses_image_tool(image_model, provider) is True
                )
            except Exception:
                responses_image_tool = False
            if responses_image_tool:
                api_mode = "responses"
                res = _run_responses_images(
                    image_model=image_model,
                    mainline_model=mainline_model,
                    prompt=prompt,
                    size=size2,
                    n=n,
                    quality=quality,
                    background=background,
                    output_format=output_format,
                    output_compression=output_compression,
                )
            else:
                api_mode = "images"
                res = _run_openai_images(
                    provider=provider,
                    image_model=image_model,
                    prompt=prompt,
                    size=size2,
                    n=n,
                    moderation=moderation,
                    quality=quality,
                    background=background,
                    output_format=output_format,
                    output_compression=output_compression,
                    stream=stream,
                    partial_images=partial_images,
                )
            b64_list = res.get("b64_list") or []
            url_list = res.get("url_list") or []
            meta_payload["items"] = res.get("items") or []
            partial_b64_list = res.get("partial_b64_list") or []
            if partial_b64_list:
                partial_dir = _ensure_dir(os.path.join(outdir, "partials"))
                partial_saved.extend(
                    _save_many(
                        partial_dir,
                        f"{file_prefix}_partial",
                        ts,
                        partial_b64_list,
                        save_format,
                    )
                )
            if b64_list:
                saved.extend(_save_many(outdir, file_prefix, ts, b64_list, save_format))
            if url_list:
                meta_payload["downloaded_urls"] = []
                for i, url in enumerate(url_list):
                    fn = (
                        f"{file_prefix}_{ts}_url_{i + 1}.{_image_extension(save_format)}"
                        if len(url_list) > 1
                        else f"{file_prefix}_{ts}_url.{_image_extension(save_format)}"
                    )
                    out_path = os.path.join(outdir, fn)
                    _download_to_png(url, out_path)
                    saved.append(out_path)
                    meta_payload["downloaded_urls"].append(url)

        elif provider in ("gemini", "vertexai"):
            b64_list = _run_gemini_images(
                provider=provider,
                image_model=image_model,
                prompt=prompt,
                size=size2,
                n=n,
            )
            saved = _save_many(outdir, file_prefix, ts, b64_list, save_format)
            meta_payload["items"] = [
                {"index": i + 1, "has_b64_json": True} for i in range(len(b64_list))
            ]
        elif provider == "zai":
            from .generate_zai import generate_image_zai

            res = generate_image_zai(
                prompt=prompt,
                size=size2,
                n=n,
                quality=quality,
            )
            if not res.get("ok"):
                raise RuntimeError(res.get("error", "Z.AI image generation failed"))
            url_list = res.get("url_list") or []
            meta_payload["items"] = res.get("items") or []
            meta_payload["downloaded_urls"] = []
            for i, url in enumerate(url_list):
                fn = (
                    f"{file_prefix}_{ts}_url_{i + 1}.{_image_extension(save_format)}"
                    if len(url_list) > 1
                    else f"{file_prefix}_{ts}_url.{_image_extension(save_format)}"
                )
                out_path = os.path.join(outdir, fn)
                _download_to_png(url, out_path)
                saved.append(out_path)
                meta_payload["downloaded_urls"].append(url)

        elif provider == "grok":
            from .generate_grok import generate_image_grok

            res = generate_image_grok(
                prompt=prompt,
                size=size2,
                n=n,
                quality=quality,
            )
            if not res.get("ok"):
                raise RuntimeError(res.get("error", "Grok image generation failed"))
            url_list = res.get("url_list") or []
            b64_list = res.get("b64_list") or []
            meta_payload["items"] = res.get("items") or []
            if res.get("aspect_ratio"):
                meta_payload["aspect_ratio"] = res.get("aspect_ratio")
            if res.get("resolution"):
                meta_payload["resolution"] = res.get("resolution")
            if b64_list:
                saved.extend(_save_many(outdir, file_prefix, ts, b64_list, save_format))
            if url_list:
                meta_payload["downloaded_urls"] = []
                for i, url in enumerate(url_list):
                    # Prefer URL download when b64 was not already saved
                    if b64_list and i < len(b64_list):
                        meta_payload["downloaded_urls"].append(url)
                        continue
                    fn = (
                        f"{file_prefix}_{ts}_url_{i + 1}.{_image_extension(save_format)}"
                        if len(url_list) > 1
                        else f"{file_prefix}_{ts}_url.{_image_extension(save_format)}"
                    )
                    out_path = os.path.join(outdir, fn)
                    _download_to_png(url, out_path)
                    saved.append(out_path)
                    meta_payload["downloaded_urls"].append(url)

        else:
            return _msg(
                "err.unsupported_provider",
                "[generate_image] Unsupported provider={provider!r}",
                provider=provider,
            )

    except Exception as e:
        _record_tool_error(e, provider=provider, model=image_model)
        # Keep failures visible in CLI even when the model emits an empty
        # post-tool assistant message.
        print(
            f"[generate_image] provider={provider} model={image_model} error={type(e).__name__}: {e}",
            file=sys.stderr,
            flush=True,
        )
        return _msg(
            "err.gen_fail",
            "[generate_image] Image generation failed.\nprovider={provider} model={model} size={size} n={n}\n{err}",
            provider=provider,
            model=image_model,
            size=size,
            n=n,
            err=repr(e),
        )
    finally:
        if debug:
            try:
                spinner.stop()
            except Exception:
                pass

    meta_payload["api_mode"] = api_mode
    if save_meta:
        meta_payload["saved_files"] = saved
        meta_path = os.path.abspath(os.path.join(outdir, f"{file_prefix}_{ts}.json"))
        try:
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta_payload, f, ensure_ascii=False, indent=2, default=str)
                f.write("\n")
        except Exception:
            pass

    if saved:
        _image_debug_log(
            provider,
            f"[generate_image] saved provider={provider} model={image_model} api={api_mode} files={saved!r}",
            file=sys.stderr,
            flush=True,
        )

    if not saved:
        _image_debug_log(
            provider,
            f"[generate_image] provider={provider} model={image_model} error=no image data",
            file=sys.stderr,
            flush=True,
        )
        return _(
            "err.no_saved",
            default="[generate_image] Image data was empty",
        )

    attachments = []
    for idx, path in enumerate(saved):
        att = {
            "type": "image",
            "mime": _image_mime(save_format),
            "name": os.path.basename(path),
            "path": path,
        }
        if bool(args.get("include_base64", False)):
            try:
                with open(path, "rb") as image_file:
                    att["data_base64"] = base64.b64encode(image_file.read()).decode(
                        "ascii"
                    )
            except OSError:
                pass
        if idx < len(url_list):
            att["url"] = url_list[idx]
            att["source_url"] = url_list[idx]
        attachments.append(att)
    try:
        from ..runtime.artifact_helpers import register_artifacts

        artifacts = register_artifacts(saved, metadata=meta_payload)
        partial_artifacts = (
            register_artifacts(
                partial_saved,
                metadata={**meta_payload, "partial": True},
            )
            if partial_saved
            else []
        )
    except Exception:
        artifacts = []
        partial_artifacts = []

    record_image_success(len(saved), artifacts)

    data: dict[str, Any] = {
        "provider": provider,
        "api_mode": api_mode,
        "artifacts": artifacts,
        "partial_artifacts": partial_artifacts,
        "model": image_model,
        "prompt": prompt,
        "size": size2,
        "n": n,
        "output_dir": outdir,
        "saved_files": saved,
        "partial_files": partial_saved,
        "attachments": attachments,
    }
    if save_meta:
        data["meta_path"] = meta_path

    open_flag = (env_get("UAGENT_IMAGE_OPEN") or "").strip().lower()
    should_open = not bool(getattr(cb, "is_gui", False)) and open_flag not in (
        "0",
        "false",
        "no",
        "off",
    )
    if should_open:
        opened_any = False
        for path in saved:
            if open_image_with_default_app(path):
                opened_any = True
        if opened_any:
            print(
                _msg(
                    "log.opened_default_app",
                    "[INFO] Opened image file with the default app.",
                ),
                file=sys.stderr,
            )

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
